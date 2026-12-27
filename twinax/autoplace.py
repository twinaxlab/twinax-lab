"""Automatic placement: which machine each device of a start goes to. Pure: no network, no disk, no clock.

Rules (spec 5.3, plan 3): a pinned device goes to its machine; the others are scored over the machines that can take
them: the device must fit the RAM that is left (hard), healthy before degraded, image already there, cabled neighbours
already there, most RAM left. A device that cannot be placed is skipped with its reason; the others still start
(the user decides what runs: a partial topology is normal, never a reason to refuse the rest)."""
import math, os, sys

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))   # display, outside: shared with the agent
MASTER = "master"
NEEDS = {"qemu": "kvm", "vpcs": "vpcs", "iol": "iol", "docker": "container", "dynamips": "dynamips_run",   # same as placement.NEEDS: other types stay on the master
         "ethswitch": "swnodes", "ethhub": "swnodes", "frswitch": "swnodes", "atmswitch": "swnodes"}      # built in (brief L6f)
DEFAULT_MB = {"qemu": 1024, "vpcs": 64}                # RAM guess when the node does not say (others: 256)
RESERVE_MB, RESERVE_PCT = 512, 5                      # kept free on every machine for the machine itself


def need_mb(dev):
    try:
        v = int(float(dev.get("ram") or 0))
    except (TypeError, ValueError):
        v = 0
    return v if v > 0 else DEFAULT_MB.get(dev.get("type"), 256)


def reserve_mb(m):
    """RAM kept free on a machine for the machine itself: what the machine reports (`reserve_mb` in its caps), else
    RESERVE_MB or RESERVE_PCT of its RAM, the larger. Placement and the ordered start both use this one figure."""
    own = (m.get("caps") or {}).get("reserve_mb")
    if isinstance(own, (int, float)) and not isinstance(own, bool) and own >= 0:
        return int(own)
    return max(RESERVE_MB, int(m.get("total_mb") or 0) * RESERVE_PCT // 100)


def budget(m):
    """RAM a machine can still give to new devices: its free RAM minus a reserve, and never more than its memory wall for
    labs has left (`wall`: max_mb, used_mb, as its kernel reports them). None free = unknown = no limit."""
    free = m.get("free_mb")
    if free is None:
        return math.inf
    left = int(free) - reserve_mb(m)
    w = m.get("wall") if isinstance(m.get("wall"), dict) else {}
    if w.get("ok") and isinstance(w.get("max_mb"), int) and isinstance(w.get("used_mb"), int):
        left = min(left, w["max_mb"] - w["used_mb"])
    return max(0, left)


class _Shared(dict):
    """RAM left per machine; the agent beside the master (caps agent_port) is an alias of the master: one host, one budget."""
    def __init__(self, alias):
        super().__init__()
        self.alias = alias

    def __getitem__(self, k):
        return dict.__getitem__(self, self.alias.get(k, k))

    def __setitem__(self, k, v):
        dict.__setitem__(self, self.alias.get(k, k), v)


def lacks(dev, caps):
    """What an agent with these caps lacks to start this device, or "" when its start would be taken. The ONE rule of
    where a device can run, asked by the planner (_can_run), the Move popup and a quick move (mover.cannot_run): every
    check of the start (live.day0_check, serial_check, screen_check, agent_check, l6f_ovs.check) and the outside
    networks' (_no_outside) has its counterpart here (fourth review 12-06: each asked a different subset, and a device was
    placed or moved where its start was refused). When several are missing, the first here is the one said (_why_not),
    which need not be the start's first. `dev`: type, multivm, smbios, uefi (the processor type whose UEFI firmware it needs), ovs, serial, day0
    (the delivery), console, outside."""
    caps = caps or {}
    need = NEEDS.get(dev.get("type"))
    if not need or not caps.get(need):
        return "type"
    if dev.get("multivm") and not caps.get("multivm"):
        return "multivm"
    if dev.get("ctr_init") and not caps.get("ctr_init"):
        return "ctr_init"
    if dev.get("smbios") and not caps.get("multivm"):     # a lone Nokia node's card line: the launcher of several VMs puts it on
        return "smbios"
    if dev.get("uefi"):                                   # firmware named by file name: the agent puts its own in (l6g_firmware)
        if not isinstance(caps.get("uefi"), list):
            return "uefi_old"                             # an agent from before that passes the name on: QEMU finds no file
        if dev["uefi"] not in caps["uefi"]:
            return "uefi"                                 # the agent refuses a UEFI guest where it has no firmware for its arch
        sec = caps.get("uefi_secure")                     # an agent that does not say (older): its start answers
        if dev.get("uefi_secure") and isinstance(sec, list) and dev["uefi"] not in sec:
            return "uefi_secure"
    if dev.get("ovs") and not caps.get("ovs"):
        return "ovs"
    if dev.get("serial") and not caps.get("iol_serial"):
        return "serial"
    if dev.get("disk_bus"):                               # a SATA or SCSI disk: an agent from before its controller table
        have = caps.get("disk_controllers")               # gave QEMU `if=lsi` and the start failed (audit 12-13, A2-09); one
        if have is None and "ctr_init" in caps:           # that says ctr_init (12-11) has the table of 12-08 already
            have = ("lsi", "megasas", "mptsas", "sata")
        if not set(dev["disk_bus"]) <= set(have or ()):
            return "disk_bus"
    import clusterspec
    if clusterspec.day0_why({"day0": dev.get("day0")}, caps):
        return "day0"
    import display
    if display.can_build(dev, caps):
        return "display"
    if _no_outside({"id": "", "caps": caps}, dev):
        return "outside"
    return ""


def _can_run(m, dev):
    if m["id"] == MASTER:                               # "the master" builds nothing itself: its own agent is a member like any other
        return False
    return not lacks(dev, m.get("caps"))


_UPDATE = "update that machine's agent, or pick another machine"
# a container with its own init needs more than an agent update: the machine's cgroup v2 mounted with nsdelegate, so the
# device cannot raise its own walls (agent caps._ctr_init); both causes said, never only the update
CTR_INIT_NEEDS = "that needs an up-to-date agent and cgroup v2 mounted with nsdelegate there"


def _why_not(m, dev):
    """The sentence of why this machine cannot run this device (lacks), in the start check's words."""
    why = lacks(dev, m.get("caps"))
    if why == "multivm":
        return f"whose agent cannot run a device made of several VMs: {_UPDATE}"
    if why == "smbios":
        return f"whose agent cannot give a Nokia node its card line: {_UPDATE}"
    if why == "ctr_init":
        return f"which cannot run a container with its own init (like cEOS): {CTR_INIT_NEEDS}, or pick another machine"
    if why == "uefi":
        return f"which has no UEFI firmware for {dev.get('uefi')} devices: install the OVMF (edk2) package there, or pick another machine"
    if why == "uefi_secure":
        return (f"which has no UEFI firmware with secure boot for {dev.get('uefi')} devices: install the OVMF (edk2) package "
                "that has it there, or pick another machine")
    if why == "uefi_old":
        return f"whose agent cannot give a device its UEFI firmware: {_UPDATE}"
    if why == "ovs":
        return "which has no Open vSwitch for this device's Open vSwitch network: pick another machine"
    if why == "serial":
        return f"whose agent cannot carry a serial link: {_UPDATE}"
    if why == "disk_bus":
        return f"whose agent cannot give it a {'/'.join(dev.get('disk_bus') or [])} disk controller: {_UPDATE}"
    if why == "day0":
        return f"whose agent cannot give this device its day-0 files: {_UPDATE}"
    if why == "display":
        import display
        return f"which cannot give it a {dev.get('console')} console: {display.can_build(dev, m.get('caps'))}"
    if why == "outside":
        return f"which is not on the outside network {_said(_no_outside(m, dev))}: pick another machine"
    import placement
    return f"which cannot run {placement.need_kind(dev.get('type'))}"


def _said(tags):
    """Outside networks in people's words: a LAN by its addresses (lan:192.168.1.0-24 -> 192.168.1.0/24), a card by name."""
    try:
        import outside
        return ", ".join((p[1] if p and p[0] in ("lan", "card") else
                          "Cloud0 (its default route leaves by no network card)" if t == outside.DEFAULT else t)
                         for t, p in ((t, outside.parse(t)) for t in tags))
    except ImportError:
        return ", ".join(tags)


def _local_tags(dev):
    """The device's outside networks that exist on one machine only (NAT, private...)."""
    try:
        import outside
        return [t for t in dev.get("outside") or () if outside.made_here(t)] or ["shared"]
    except ImportError:
        return ["shared"]


def _joined(tags, caps, other):
    try:
        import outside
        return outside.joined(tags, caps, other)
    except ImportError:
        return False


def _name(by_id, mid):
    return "this server" if mid == MASTER else (by_id.get(mid) or {}).get("name") or str(mid)


def _no_outside(m, dev):
    """The outside-network tags of the device this machine has no bridge for (its caps say which it has), [] when none:
    such a machine is never chosen for it automatically, and a pin to it is said in one sentence."""
    rows =[r for r in (m.get("caps") or {}).get("outside") or () if isinstance(r, dict)]
    try:
        import outside                                  # made-on-use clouds (private:*, udp:*) match by their prefix (lane L8)
        return [t for t in dev.get("outside") or [] if not outside.can(t, rows)]
    except ImportError:
        have = {r.get("tag") for r in rows if r.get("usable")}
        return [t for t in dev.get("outside") or [] if t not in have]


NO_IOL_KEY = "no IOL licence key"


def _refused(m, dev):
    """What the device's own image said when it refused to run on this machine (an IOL licence that does not cover it), or
    None. Only the automatic choice leaves such a machine out; a pin is still tried."""
    if dev.get("type") == "iol" and m.get("no_iol_key"):            # known before a first start fails there (agy F-26)
        return NO_IOL_KEY
    return (m.get("refused") or {}).get(dev.get("image") or "")


def _gb(mb):
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{int(mb)} MB"


def plan(devices, members, pins=None, cached=None, links=None, placed=None, reach=None):
    """-> ({node: member id} for the devices that fit, {node: reason} for the ones that do not).
    devices: [{node, name, type, ram, image}] to start now.   members: [{id, name, state, free_mb, total_mb, caps, load}]
    (every machine that exists; only healthy/degraded take devices).   pins: {node: member id} (user choice).
    cached(member id, image) -> bool.   links: {node: {neighbour nodes}}.
    placed: {node: member id} for neighbours that already run or are placed, so cabling can pull towards them.
    reach(a, b) -> bool: the two machines can carry a cable between them. No path is a hard constraint: a device is
    never put where it could not reach the machine of a cabled neighbour."""
    pins, links, placed = pins or {}, links or {}, dict(placed or {})
    cached = cached or (lambda mid, image: False)
    reach = reach or (lambda a, b: True)
    by_id = {m["id"]: m for m in members}
    left = _Shared({m["id"]: MASTER for m in members if (m.get("caps") or {}).get("agent_port") and MASTER in by_id})
    for m in members:                                        # both views of the master's host measure the same RAM: the smaller wins
        left[m["id"]] = min(left[m["id"]], budget(m)) if left.alias.get(m["id"], m["id"]) in dict.keys(left) else budget(m)
    usable = [m for m in members if m["state"] in ("healthy", "degraded")]
    out, skipped = {}, {}

    def cut(dev, mid):
        """The machine of a cabled neighbour that `mid` has no path to, or None."""
        for n in sorted(links.get(dev["node"]) or ()):
            other = placed.get(n)
            if other and other != mid and not reach(mid, other):
                return other
        return apart(dev, mid)

    def apart(dev, mid):
        """The machine of a device sharing a made-here cloud (NAT, private...) with it, when that is not `mid`: such a
        network exists on one machine only (audit 12-13, E2-03)."""
        local = dev.get("local") or {}
        for n in local:
            other = placed.get(n)
            if other and left.alias.get(other, other) != left.alias.get(mid, mid) and not (
                    isinstance(local, dict) and _joined(local[n], caps_of(mid), caps_of(other))):
                return other
        return None

    def caps_of(mid):
        return ((host if mid == MASTER else by_id.get(mid)) or {}).get("caps")

    def put(dev, mid):
        out[dev["node"]] = placed[dev["node"]] = mid
        left[mid] -= need_mb(dev)

    host = next((m for m in members if (m.get("caps") or {}).get("agent_port")), None)

    def checked(m, dev):
        """The machine whose checks a pin to `m` must pass: a pin to this server is its own agent's, which then runs it
        (audit 12-08, M22: a pin to "this server" skipped the UEFI, Open vSwitch and outside-network checks and failed
        later in the start)."""
        if m["id"] != MASTER:
            return m
        return {**host, "name": m["name"]} if host else None

    for dev in devices:                                      # pins first: they are the user's word, and they use RAM too
        mid = pins.get(dev["node"])
        if not mid:
            continue
        m = by_id.get(mid)
        if m is not None and checked(m, dev) is None:
            skipped[dev["node"]] = f"pinned to {m['name']}, where nothing builds it: unpin it or pick another machine"
            continue
        if m is not None:
            m = checked(m, dev)
        if m is None:
            skipped[dev["node"]] = "pinned to a machine that no longer exists: unpin it or pick another machine"
        elif m["state"] not in ("healthy", "degraded"):
            skipped[dev["node"]] = f"pinned to {m['name']}, which is {m['state'].replace('_', ' ')}: unpin it or move it"
        elif m["id"] != MASTER and _no_outside(m, dev):
            skipped[dev["node"]] = (f"pinned to {m['name']}, which is not on the outside network "
                                    f"{_said(_no_outside(m, dev))}: pick another machine")
        elif not _can_run(m, dev):
            skipped[dev["node"]] = f"pinned to {m['name']}, {_why_not(m, dev)}"
        elif need_mb(dev) > left[mid]:
            skipped[dev["node"]] = f"needs {_gb(need_mb(dev))}; {m['name']} (its pin) has {_gb(max(left[mid], 0))} free"
        elif apart(dev, mid):
            skipped[dev["node"]] = (f"pinned to {m['name']}, but a device on the same {_said(_local_tags(dev))} network runs on "
                                    f"{_name(by_id, apart(dev, mid))}, and that network exists on one machine only: pin both "
                                    "to one machine")
        elif cut(dev, mid):
            skipped[dev["node"]] = (f"pinned to {m['name']}, which can't reach {by_id[cut(dev, mid)]['name']}, where a cabled device is: "
                                    "unpin it or pick another machine")
        if dev["node"] in skipped:
            continue
        put(dev, mid)

    free_devs = [d for d in devices if d["node"] not in pins]
    for dev in sorted(free_devs, key=lambda d: (-need_mb(d), d["node"])):     # big ones first: they are the hard ones to fit
        need = need_mb(dev)
        fits = [m for m in usable if _can_run(m, dev) and not _refused(m, dev) and need <= left[m["id"]]]
        if not fits:
            why = _free(usable, left, dev)               # its size matters only where a machine could run it (Duet N-101)
            skipped[dev["node"]] = (f"needs {_gb(need)}; " if why.startswith("free now") else "") + why
            continue
        ok = [m for m in fits if not cut(dev, m["id"])]
        if not ok:
            home = next((apart(dev, m["id"]) for m in fits if apart(dev, m["id"])), None)
            skipped[dev["node"]] = (f"a device on the same {_said(_local_tags(dev))} network runs on {_name(by_id, home)}, which "
                                    "cannot take this one too, and that network exists on one machine only" if home
                                    else "no machine can reach the machines its cabled devices are on")
            continue
        fits = ok
        near = links.get(dev["node"]) or ()

        def score(m):
            mid = m["id"]
            tier = 1 if m["state"] == "healthy" else 0                       # degraded only when the healthy ones are full
            has = 1 if cached(mid, dev.get("image")) else 0
            neigh = sum(1 for n in near if placed.get(n) == mid)
            spare = left[mid] - need
            spare = 1e12 if spare == math.inf else spare
            return (tier, has, neigh, spare)
        put(dev, max(fits, key=score)["id"])

    return out, skipped


def neighbours(view):
    """{node: {nodes that share a network with it}} from unl.view: the cables that would cross machines."""
    on = {}
    for nid, n in (view.get("nodes") or {}).items():
        for f in (n.get("interfaces") or {}).values():
            if (f or {}).get("network_id"):
                on.setdefault(f["network_id"], set()).add(int(nid))
    out = {}
    for members in on.values():
        for n in members:
            out.setdefault(n, set()).update(members - {n})
    return out


def group_host(devs, members, first=None, left=None, reach=None):
    """The machine a group of devices joined by serial links goes to when none of them is anchored anywhere: the one that
    takes the most of the group (runs it: lacks, its image not refused, `reach(mid, dev)`; and has its RAM, from `left(m)`,
    the RAM the plan leaves there, else its budget), then `first` (where the plan put one of them), then the most RAM.
    The devices it cannot take are skipped by the plan, each with its own reason; the rest start (place what fits).
    None: no machine takes any of them (full review 12-06, C6; review of its fix, item 3)."""
    left = left or budget
    reach = reach or (lambda mid, d: True)
    best, key = None, None
    for m in members:
        if m.get("state") not in ("healthy", "degraded"):
            continue
        room, took = left(m), 0
        for d in devs:
            if _can_run(m, d) and not _refused(m, d) and reach(m["id"], d) and need_mb(d) <= room:
                room, took = room - need_mb(d), took + 1
        k = (took, m["id"] == first, left(m))
        if took and (key is None or k > key):
            best, key = m["id"], k
    return best


def _free(usable, left, dev):
    """What each machine that could run this device still has, for the skip reason."""
    can = [m for m in usable if _can_run(m, dev) and not _refused(m, dev)]
    said = "".join(f"; not {m['name']}, " + ("which has no IOL licence key" if _refused(m, dev) == NO_IOL_KEY else f"where its image did not run ({_refused(m, dev)})") for m in usable if _can_run(m, dev) and _refused(m, dev))
    if not can:
        # each machine that has the type but lacks what only a newer agent or OVS gives, named, in the start's words
        # (fourth review 12-06, item 4: the reason and the machine were cut off)
        lacking = [f"{m['name']}, {_why_not(m, dev)}" for m in usable if m["id"] != MASTER and lacks(dev, m.get("caps")) not in ("", "type")]
        if lacking:
            return "no machine that is up can run it: " + "; ".join(lacking) + said
        import placement
        need = NEEDS.get(dev.get("type"))
        none = f": none has {placement.need_word(need)}" if need and not any((m.get("caps") or {}).get(need) for m in usable if m["id"] != MASTER) else ""
        return f"no machine that is up can run {placement.need_kind(dev.get('type'))}{none}" + said
    return "free now: " + ", ".join(f"{m['name']} {_gb(max(left[m['id']], 0))}" for m in can) + said

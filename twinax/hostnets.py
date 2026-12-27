"""The host networks a lab can plug into (F42, 2026-12-02): what this machine reports, never a fixed list of ten.

Each `pnetN` bridge that exists on the host is one entry: its id (what labs store, never renamed), a label for people
built from what is behind it (the interface bridged in and the bridge's own address), and whether it is usable now.
The NAT cloud (core.NAT_IF) is labelled as such. A bridge with nothing behind it is still listed, marked so.

    networks(sysfs="/sys/class/net", addr=ip_addrs, nat_if="pnet9") -> [{"id", "label", "detail", "usable"}]

The clouds are automatic, made by the machine that runs the device (agent/outside.py):
    list()          -> one entry per real card, the NAT cloud, the private networks in use:
                       [{"id", "name", "kind": wired|wifi|nat|private, "method", "usable", "detail", "legacy"?}]
    map_legacy(n)   -> the cloud id an old lab's Cloud<n> (pnet<n>) stands for on this machine when nothing fixed it
    legacy_table()  -> {"pnet<n>": cloud id}: what each Cloud<n> is, fixed once (audit 12-08, M80)
    picker()        -> what the lab editor's network list shows: the host's own pnet bridges while they exist (networks()), else the
                       ten Cloud ids old and new labs store, each named after the cloud it is here
"""
import json, os, re, shutil, subprocess, sys

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))

PNET = re.compile(r"^pnet(\d+)$")


def ip_addrs():
    """{interface: ["10.0.0.1/24", ...]} from `ip -j -4 addr`; {} when ip is missing or says nothing."""
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr"], capture_output=True, text=True, timeout=5).stdout
        return {i["ifname"]: [f'{a["local"]}/{a["prefixlen"]}' for a in i.get("addr_info", []) if a.get("local")] for i in json.loads(out or "[]")}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return {}


def _members(sysfs, bridge):
    """The interfaces bridged into `bridge` that are not devices' taps (a tap of a running device is not "the network")."""
    try:
        names = sorted(os.listdir(os.path.join(sysfs, bridge, "brif")))
    except OSError:
        return []
    return [n for n in names if not n.startswith(("vunl", "nt", "tap", "veth", "vnet"))]


def networks(sysfs="/sys/class/net", addr=ip_addrs, nat_if="pnet9"):
    try:
        bridges = sorted((b for b in os.listdir(sysfs) if PNET.match(b) and os.path.isdir(os.path.join(sysfs, b, "bridge"))),
                         key=lambda b: int(b[4:]))
    except OSError:
        return []
    ips = addr() or {}
    out = []
    for b in bridges:
        members, own = _members(sysfs, b), ips.get(b, [])
        behind = ", ".join(members)
        if b == nat_if:
            label, detail, usable = "NAT to the internet", f"twinax lab's NAT network{f' ({own[0]})' if own else ''}", True
        elif members or own:
            label = f"Bridged to {behind}" if members else "Host bridge"
            detail = ", ".join(x for x in (behind and f"interface {behind}", own and f"address {own[0]}") if x)
            usable = True
        else:
            label, detail, usable = "Not connected", "nothing is bridged into it on this machine", False
        out.append({"id": b, "label": f"{label} ({b})", "detail": detail, "usable": usable})
    return out


# ---------------------------------------------------------------- automatic clouds (lane L8, contract C6)
def _run(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        return p.returncode, p.stdout or ""
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def _name(card):
    return f"{'Wi-Fi' if card['kind'] == 'wifi' else 'LAN'} ({card['iface']})"


def list(sysfs="/sys/class/net", run=_run, addr=ip_addrs, state=None):     # the name contract C6 gives (the builtin is unused here)
    """One entry per real card (named after it, none for a card that is not there), the NAT cloud, and each private
    network a lab uses now. `legacy` = the old Cloud id (pnet<n>) that maps to the entry here."""
    import outside
    have = outside.cards(sysfs, run)
    ips = addr() or {}
    out = []
    for c in have:
        own = ips.get(c["bridge"] or c["iface"]) or []
        how = {"bridge": f"through the host bridge {c['bridge']}", "direct": "devices are machines of their own on this LAN",
               "shared-mac": "devices share the card's address on the air, routed by this machine"}[outside.method_of(c)]
        row = {"id": outside.CARD + c["iface"], "name": _name(c), "kind": c["kind"], "method": outside.method_of(c), "usable": True,
               "detail": f"{how}{f'; this machine is {own[0]}' if own else ''}"}
        if c["index"] < outside.NAT_LEGACY:
            row["legacy"] = f"pnet{c['index']}"
        out.append(row)
    lacks = "" if shutil.which("dnsmasq") else outside.NO_DHCP          # shown as not usable, with why (Duet N-103)
    out.append({"id": outside.NAT, "name": "NAT to the internet", "kind": "nat", "method": "nat", "usable": not lacks,
                "detail": lacks or f"{outside.NAT_NET}, addresses by DHCP, your LAN refused", "legacy": f"pnet{outside.NAT_LEGACY}"})
    try:
        with open(state or os.path.join(outside.STATE_DIR, "clouds.json")) as f:
            clouds = json.load(f)
    except (OSError, ValueError):
        clouds = {}
    for b, info in sorted((clouds if isinstance(clouds, dict) else {}).items()):
        p = outside.parse((info or {}).get("id"))
        if info.get("kind") == "private" and p and os.path.isdir(os.path.join(sysfs, b)):
            gw = str(info.get("net") or "").rsplit(".", 1)[0] + ".1"
            out.append({"id": info["id"], "name": f"Private network {p[1]}", "kind": "private", "method": "private", "usable": True,
                        "detail": f"the labs using it on this machine; the host is on it at {gw}, answers ping and gives no addresses"})
    return out


def map_legacy(n, sysfs="/sys/class/net", run=_run):
    """The cloud id an old lab's Cloud<n> (network type pnet<n>) is on this machine."""
    import outside
    return outside.map_legacy(n, outside.cards(sysfs, run))


def legacy_table(path, sysfs="/sys/class/net", run=_run):
    """What Cloud1..Cloud8 of every lab are, fixed the first time the master shows or starts them, so they never move with
    the order of its cards (a new card, a new default route): Cloud<n> is the network of the master's card n then, by its
    IPv4 network (lan:<net>: the same LAN on whatever machine runs the device), or that card by name when it has no
    address. Kept in `path` ({"pnet<n>": cloud id}), written under a lock (two starts at once fix the same meaning once).
    {} while the host's own pnet bridges exist: they still carry the Clouds. Never raises."""
    import fcntl, outside
    if networks(sysfs, addr=lambda: {}):
        return {}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".lock", "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            table = outside.read(path)
            new = dict(table)
            have = outside.cards(sysfs, run)
            for c in have:
                if 1 <= c["index"] <= 8 and c["index"] != outside.NAT_LEGACY:
                    new.setdefault(f"pnet{c['index']}", outside.lan_tag(c["nets"][0]) if c.get("nets") else outside.CARD + c["iface"])
            if new != table:
                with open(path + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(new, f, indent=1, sort_keys=True)
                os.replace(path + ".tmp", path)
            return new
    except OSError as e:
        print(f"hostnets: the Clouds' meaning could not be kept in {path}: {e}", file=sys.stderr)
        return outside.read(path)


def picker(sysfs="/sys/class/net", addr=ip_addrs, nat_if="pnet9", run=_run, table=None, nat_on=True):
    """The lab editor's list. While the host's pnet bridges exist: exactly networks() (today's ids and labels). Without them: the ten
    Cloud ids a lab stores (pnet0..pnet9, unchanged in the lab file), each named after what it is on this machine."""
    got = networks(sysfs, addr, nat_if)
    if got:
        return got
    import outside
    have = outside.cards(sysfs, run)
    by = {c["iface"]: c for c in have}
    out = []
    for n in range(10):
        cid = (table or {}).get(f"pnet{n}") or outside.map_legacy(n, have)
        p = outside.parse(cid) or ("private", n)
        usable = True
        if p[0] == "lan":
            c = next((c for c in have if p[1] in (c.get("nets") or ())), None)
            label = f"{_name(c)}, {p[1]}" if c else f"Network {p[1]}"
            detail = f"devices reach {p[1]}" + ("" if c else "; no card of this machine is on it now")
            usable = bool(c)
        elif p[0] == "card":
            label, detail = (_name(by[p[1]]), f"devices reach the network of {p[1]}") if p[1] in by else \
                (f"Card {p[1]}", f"{p[1]} is not on this machine now")
            usable = p[1] in by
        elif p[0] == "nat":
            label = "NAT to the internet"
            usable = bool(shutil.which("dnsmasq"))
            detail = outside.NO_DHCP if not usable else f"{outside.NAT_NET}, addresses by DHCP" if nat_on else "switched off: an administrator turns it on under Tools, NAT cloud"
        else:
            label, detail = f"Private network {p[1]}", "the labs using it on this machine; the host is on it, answers ping and gives no addresses"
        out.append({"id": f"pnet{n}", "label": label, "detail": detail, "usable": usable, "cloud": cid})
    return out

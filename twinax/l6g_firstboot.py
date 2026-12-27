#!/usr/bin/env python3
"""First-boot setup inside twinax's installer: hostname, address (DHCP or fixed), DNS, NTP servers and the
outbound proxy, for a machine whose network is not set up yet.

It never touches a machine whose network is already set up (design 12-05: the owner's Fedora SSD keeps its network): any
network configuration that exists (NetworkManager, netplan, systemd-networkd in /etc, /run or a vendor folder, ifupdown,
ifcfg files, wicked, connman, dhcpcd, iwd, netifrc, netctl), a network manager of those running, a default route or a
real card with a global address (something set the machine up, a cloud image's DHCP included) means "set up", and the
setup ends there. It acts only on a first install (install.sh passes --first-install when the server's data folder did not
exist yet), never during an update; and once it has run and decided (set it up, found it set up, or an update), a done mark
keeps it from acting at any later install, whatever the network looks like then (review 12-05, re-check).

Otherwise it writes the configuration through what the machine runs (caps): netplan, NetworkManager, systemd-networkd or
ifupdown, in that order of preference; NTP through systemd-timesyncd or chrony; the proxy through l6g_proxy. Every file
it creates or changes is recorded, with a copy of the old content, so `--undo` puts the machine back.

    l6g_firstboot.py --if-needed --first-install
                                            the installer's call on a first install: on a terminal, ask (every answer
                                            pre-filled); without one, DHCP on the wired cards, nothing else changed;
                                            --if-needed alone (an update) only writes the done mark
    l6g_firstboot.py --check                say whether the network is set up, and by what
    l6g_firstboot.py --undo                 remove what an earlier run wrote
"""
import contextlib
import fnmatch, glob, ipaddress, json, os, re, shutil, subprocess, sys, time
import durable                  # its renames reach the disk whole, also run on its own (LF-12)

STATE = os.environ.get("TWINAX_STATE", "/var/lib/twinax")
NAME_OK = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
IF_OK = re.compile(r"^[A-Za-z0-9_.@-]{1,15}$")
HOST_OK = re.compile(r"^[A-Za-z0-9.\-]{1,253}$")


class Bad(Exception):
    pass


def P(root, path):
    return os.path.join(root or "/", path.lstrip("/"))


def _run(run, cmd, timeout=60):
    try:
        p = run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


# ------------------------------------------------------------------ is the network set up already?
def _networkd_files(root=None):
    """systemd-networkd setups: any file in /etc or /run/systemd/network (an admin's, netplan's or the initramfs's: a .link
    alone counts too, never touching is the safe side), and a vendor .network (/usr/lib, /lib) that could match a real
    card. systemd ships vendor files for containers, VMs, tunnels and Wi-Fi ad-hoc on every distro (80-container-*.network,
    80-vm-vt.network ...); counting those would mean "set up" everywhere, so a vendor file whose [Match] names only a kind
    (veth, sit ...), a Wi-Fi mode, a type no card has or names none of this machine's cards is not a setup."""
    found = []
    for d in ("etc/systemd/network", "run/systemd/network"):
        found += [f for f in glob.glob(P(root, d + "/*")) if not f.endswith(".example") and not os.path.isdir(f)]
    real = [c["name"] for c in cards(root)]
    for d in ("usr/lib/systemd/network", "lib/systemd/network"):
        for f in glob.glob(P(root, d + "/*.network")):
            try:
                with open(f) as fh:
                    text = fh.read()
            except OSError:
                continue
            m = re.search(r"(?ms)^\s*\[Match\]\s*$(.*?)(?=^\s*\[|\Z)", text)
            keys = {}
            for line in (m.group(1) if m else "").splitlines():
                k, sep, v = line.partition("=")
                if sep and not line.lstrip().startswith(("#", ";")):
                    keys.setdefault(k.strip(), []).extend(v.split())
            pos = lambda k: [v for v in keys.get(k, []) if not v.startswith("!")]
            names = keys.get("Name", [])
            if (pos("Kind") or keys.get("WLANInterfaceType") or [t for t in pos("Type") if t not in ("ether", "wlan")]
                    or (names and not names[0].startswith("!") and not any(fnmatch.fnmatch(c, n) for c in real for n in names))):
                continue
            found.append(f)
    return found


def _routed(root=None):
    """A default route is in force (IPv4, or IPv6 through a real card): the machine has a network that works."""
    def rows(f):
        try:
            with open(P(root, f)) as h:
                return [x.split() for x in h]
        except OSError:
            return []
    return (any(len(x) > 7 and x[1] == x[7] == "00000000" for x in rows("proc/net/route"))
            or any(len(x) > 9 and x[0] == "0" * 32 and x[1] == "00" and x[9] != "lo" for x in rows("proc/net/ipv6_route")))


def _addressed(root, run, which):
    """The first real card with a global address (set up by something), or ""."""
    if not which("ip"):
        return ""
    real = {c["name"] for c in cards(root)}
    rc, out = _run(run, ["ip", "-j", "addr", "show", "scope", "global"], 10)
    try:
        links = json.loads(out) if rc == 0 else []
    except ValueError:
        links = []
    return next((x["ifname"] for x in (links if isinstance(links, list) else [])
                 if isinstance(x, dict) and x.get("ifname") in real and x.get("addr_info")), "")


def configured(root=None, run=subprocess.run, which=shutil.which):
    """(True, by what) when any network setup exists on this machine, else (False, "")."""
    files = {"netplan": glob.glob(P(root, "etc/netplan/*.y*ml")),
             "systemd-networkd": _networkd_files(root),
             "NetworkManager": glob.glob(P(root, "etc/NetworkManager/system-connections/*"))
             + glob.glob(P(root, "run/NetworkManager/system-connections/*")),
             "ifcfg": [f for f in glob.glob(P(root, "etc/sysconfig/network-scripts/ifcfg-*")) if not f.endswith("ifcfg-lo")],
             "wicked": [f for f in glob.glob(P(root, "etc/sysconfig/network/ifcfg-*")) if not f.endswith("ifcfg-lo")]
             + glob.glob(P(root, "etc/wicked/ifconfig/*.xml")),
             "connman": glob.glob(P(root, "var/lib/connman/*.config")) + glob.glob(P(root, "var/lib/connman/*/settings")),
             "iwd": [f for x in ("psk", "open", "8021x") for f in glob.glob(P(root, f"var/lib/iwd/*.{x}"))],
             "netctl": [f for f in glob.glob(P(root, "etc/netctl/*")) if os.path.isfile(f)]}   # profiles; examples/ is a folder
    for by, found in files.items():
        if found:
            return True, by
    try:
        with open(P(root, "etc/network/interfaces")) as f:
            text = f.read()
        if re.search(r"(?m)^\s*iface\s+(?!lo\b)\S+", text):
            return True, "ifupdown"
    except OSError:
        pass
    if any(os.path.getsize(f) for f in glob.glob(P(root, "etc/network/interfaces.d/*")) if os.path.isfile(f)):
        return True, "ifupdown"
    try:                                                      # netifrc (Gentoo): any setting line (config_eth0=..., modules=...)
        with open(P(root, "etc/conf.d/net")) as f:
            if re.search(r"(?m)^\s*[A-Za-z_]\w*\s*=", f.read()):
                return True, "netifrc"
    except OSError:
        pass
    try:
        with open(P(root, "etc/dhcpcd.conf")) as f:
            if re.search(r"(?m)^\s*(interface|static|profile|ssid)\s", f.read()):
                return True, "dhcpcd"
    except OSError:
        pass
    if which("systemctl"):                                    # a network manager that runs now manages the network
        units = ("wicked", "connman", "dhcpcd", "iwd")
        rc, out = _run(run, ["systemctl", "is-active", *units], 10)
        for unit, st in zip(units, out.split()):
            if st.strip() == "active":
                return True, unit
    if which("ip"):
        rc, out = _run(run, ["ip", "-j", "route", "show", "default"], 10)
        if rc == 0 and out.strip() not in ("", "[]"):
            return True, "a default route"
    if which("nmcli"):
        rc, out = _run(run, ["nmcli", "-t", "-f", "DEVICE,STATE", "device"], 10)
        if rc == 0 and re.search(r":connected$", out, re.M):
            return True, "NetworkManager"
    card = _addressed(root, run, which)
    return (True, f"an address on {card}") if card else (False, "")


def _done_mark(root=None):
    return P(root, os.path.join(STATE, "firstboot", "done"))


def _mark_done(root, why):
    """It ran and decided: every later --if-needed leaves the machine as it is."""
    mark = _done_mark(root)
    os.makedirs(os.path.dirname(mark), exist_ok=True)
    durable.write(mark, time.strftime("%Y-%m-%d %H:%M:%S ") + why + "\n")


def cards(root=None):
    """[{"name", "wifi", "carrier"}] of the machine's real network cards (the ones with a device behind them)."""
    out = []
    base = P(root, "sys/class/net")
    for n in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        d = os.path.join(base, n)
        if not os.path.exists(os.path.join(d, "device")) or not IF_OK.match(n):
            continue
        try:
            with open(os.path.join(d, "carrier")) as f:
                carrier = f.read().strip() == "1"
        except OSError:
            carrier = False
        out.append({"name": n, "wifi": os.path.exists(os.path.join(d, "wireless")) or os.path.exists(os.path.join(d, "phy80211")),
                    "carrier": carrier})
    return out


def backend(root=None, which=shutil.which, run=subprocess.run):
    """How this machine's network is configured: netplan, NetworkManager, networkd or ifupdown (None: none of them)."""
    if which("netplan"):
        return "netplan"
    if which("nmcli") and _run(run, ["systemctl", "is-enabled", "NetworkManager"], 10)[0] == 0:
        return "NetworkManager"
    if any(os.path.exists(P(root, d)) for d in ("usr/lib/systemd/systemd-networkd", "lib/systemd/systemd-networkd")):
        return "networkd"
    if which("ifup"):
        return "ifupdown"
    return None


# ------------------------------------------------------------------ settings
def check(s):
    """The settings, checked: {"hostname", "cards": {name: {"mode", "address", "gateway"}}, "dns": [], "ntp": [], "proxy"}."""
    host = str(s.get("hostname") or "").strip()
    if host and not all(NAME_OK.match(p) for p in host.split(".")):
        raise Bad("the machine's name may hold letters, digits and hyphens (dots between parts)")
    out = {"hostname": host, "cards": {}, "dns": [], "ntp": [], "proxy": str(s.get("proxy") or "").strip()}
    for name, c in (s.get("cards") or {}).items():
        if not IF_OK.match(name):
            raise Bad(f"bad card name {name!r}")
        mode = c.get("mode", "dhcp")
        if mode == "dhcp":
            out["cards"][name] = {"mode": "dhcp"}
            continue
        if mode != "static":
            raise Bad("a card is set by DHCP or to a fixed address")
        try:
            iface = ipaddress.ip_interface(str(c.get("address")))
            gw = ipaddress.ip_address(str(c["gateway"])) if c.get("gateway") else None
        except ValueError:
            raise Bad(f"{name}: the address must look like 192.168.1.10/24 and the gateway like 192.168.1.1")
        if iface.network.prefixlen == iface.max_prefixlen and iface.version == 4:
            raise Bad(f"{name}: give the address with its prefix, like 192.168.1.10/24")
        if gw and gw not in iface.network:
            raise Bad(f"{name}: the gateway {gw} is not in {iface.network}")
        out["cards"][name] = {"mode": "static", "address": str(iface), "gateway": str(gw) if gw else ""}
    for k in ("dns", "ntp"):
        for v in s.get(k) or []:
            v = str(v).strip()
            if not v:
                continue
            if k == "dns":
                try:
                    ipaddress.ip_address(v)
                except ValueError:
                    raise Bad(f"DNS servers are addresses: {v!r} is not one")
            elif not HOST_OK.match(v):
                raise Bad(f"an NTP server is a name or address: {v!r} is not one")
            out[k].append(v)
    if out["proxy"]:
        import l6g_proxy
        try:
            l6g_proxy.check(out["proxy"])
        except l6g_proxy.Bad as e:
            raise Bad(str(e))
    return out


def defaults(root=None, hostname=None):
    """What the setup proposes, and what it does with no one to ask: DHCP on the wired cards with a cable in (all wired
    cards when none has one; Wi-Fi needs a network name and key, which only a person can give)."""
    wired = [c for c in cards(root) if not c["wifi"]]
    use = [c for c in wired if c["carrier"]] or wired
    return {"hostname": hostname if hostname is not None else (os.uname().nodename or "twinax"),
            "cards": {c["name"]: {"mode": "dhcp"} for c in use}, "dns": [], "ntp": [], "proxy": ""}


# ------------------------------------------------------------------ writing, with its undo
class Journal:
    """What a run changed: files created (removed by undo), files changed (their old text restored), NM connections."""

    def __init__(self, root=None):
        # `hostname`: the name the machine had, when it was changed through hostnamectl; `proxy`: a proxy was set. Both
        # changes bypassed the record before, so an undo left the new name and the proxy in force (Codex part 3, E18)
        self.root, self.created, self.changed, self.nm, self.hostname, self.proxy = root, [], {}, [], None, False

    def write(self, path, text, mode=0o644):
        p = P(self.root, path)
        if os.path.exists(p) and path not in self.changed and path not in self.created:
            with open(p) as f:
                self.changed[path] = f.read()
        elif not os.path.exists(p) and path not in self.created:
            self.created.append(path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".twinax-part", "w") as f:
            f.write(text)
        os.chmod(p + ".twinax-part", mode)
        os.replace(p + ".twinax-part", p)

    @classmethod
    def load(cls, root=None):
        """The record of an earlier run, kept as it was: a run tried again never takes its own files for the machine's."""
        j = cls(root)
        try:
            with open(P(root, os.path.join(STATE, "firstboot", "undo.json"))) as f:
                u = json.load(f)
            j.created, j.changed, j.nm = list(u.get("created") or []), dict(u.get("changed") or {}), list(u.get("nm") or [])
            j.hostname, j.proxy = u.get("hostname"), bool(u.get("proxy"))
        except (OSError, ValueError):
            pass
        return j

    def save(self):
        d = P(self.root, os.path.join(STATE, "firstboot"))
        os.makedirs(d, exist_ok=True)
        durable.write(os.path.join(d, "undo.json"), json.dumps({
            "at": int(time.time()), "created": self.created, "changed": self.changed, "nm": self.nm,
            "hostname": self.hostname, "proxy": self.proxy}), mode=0o600)


def _netplan(s, j):
    eth = {}
    for n, c in s["cards"].items():
        e = {"dhcp4": True} if c["mode"] == "dhcp" else {"addresses": [c["address"]]}
        if c.get("gateway"):
            e["routes"] = [{"to": "default", "via": c["gateway"]}]
        if s["dns"]:
            e["nameservers"] = {"addresses": s["dns"]}
        eth[n] = e
    lines = ["# written by twinax lab's first-boot setup", "network:", "  version: 2", "  ethernets:"]
    for n, e in eth.items():                                   # YAML by hand: no library needed on the host
        lines.append(f"    {n}:")
        for k, v in e.items():
            if isinstance(v, bool):
                lines.append(f"      {k}: {'true' if v else 'false'}")
            elif k == "routes":
                lines.append(f"      routes:\n        - to: default\n          via: {v[0]['via']}")
            elif k == "nameservers":
                lines.append(f"      nameservers:\n        addresses: [{', '.join(v['addresses'])}]")
            else:
                lines.append(f"      {k}: [{', '.join(v)}]")
    j.write("/etc/netplan/60-twinax.yaml", "\n".join(lines) + "\n", 0o600)
    return [["netplan", "apply"]]


def _v6(addr):
    """Is this address (or address/prefix) an IPv6 one? The setup takes both families: each goes to its own settings
    (Codex part 3, E17: an IPv6 address went into IPv4 settings and the machine stayed off the network)."""
    return ":" in str(addr or "")


def _networkd(s, j):
    cmds = []
    for n, c in s["cards"].items():
        net = ["DHCP=yes"] if c["mode"] == "dhcp" else [f"Address={c['address']}"] + ([f"Gateway={c['gateway']}"] if c.get("gateway") else [])
        net += [f"DNS={d}" for d in s["dns"]]
        j.write(f"/etc/systemd/network/20-twinax-{n}.network", "# written by twinax lab's first-boot setup\n[Match]\n"
                f"Name={n}\n\n[Network]\n" + "\n".join(net) + "\n")
    cmds += [["systemctl", "enable", "systemd-networkd"], ["systemctl", "restart", "systemd-networkd"]]
    return cmds


def _ifupdown(s, j):
    blocks = []
    for n, c in s["cards"].items():
        b = [f"auto {n}", f"iface {n} " + ("inet6" if c["mode"] == "static" and _v6(c["address"]) else "inet") + " "
             + ("dhcp" if c["mode"] == "dhcp" else "static")]
        if c["mode"] == "static":
            b.append(f"    address {c['address']}")
            if c.get("gateway"):
                b.append(f"    gateway {c['gateway']}")
        if s["dns"]:
            b.append(f"    dns-nameservers {' '.join(s['dns'])}")
        blocks.append("\n".join(b))
    j.write("/etc/network/interfaces.d/twinax", "# written by twinax lab's first-boot setup\n" + "\n\n".join(blocks) + "\n")
    p = P(j.root, "etc/network/interfaces")
    text = open(p).read() if os.path.exists(p) else "auto lo\niface lo inet loopback\n"
    if not re.search(r"(?m)^\s*source(-directory)?\s+/etc/network/interfaces\.d", text):
        j.write("/etc/network/interfaces", text.rstrip("\n") + "\nsource /etc/network/interfaces.d/*\n")
    return [["ifup", n] for n in s["cards"]]


def _nm(s, j):
    cmds = []
    for n, c in s["cards"].items():
        name = f"twinax-{n}"
        cmd = ["nmcli", "connection", "add", "type", "ethernet", "ifname", n, "con-name", name, "connection.autoconnect", "yes"]
        if c["mode"] == "dhcp":
            cmd += ["ipv4.method", "auto"]
        else:
            fam = "ipv6" if _v6(c["address"]) else "ipv4"
            cmd += [f"{fam}.method", "manual", f"{fam}.addresses", c["address"]] + ([f"{fam}.gateway", c["gateway"]] if c.get("gateway") else [])
            if fam == "ipv6":
                cmd += ["ipv4.method", "disabled"]
        for fam, servers in (("ipv4", [d for d in s["dns"] if not _v6(d)]), ("ipv6", [d for d in s["dns"] if _v6(d)])):
            if servers and (fam == "ipv6" or "disabled" not in cmd):       # nmcli refuses an IPv4 name server on an IPv6-only card
                cmd += [f"{fam}.dns", ",".join(servers)]
        if name in j.nm:                                      # a run that failed half-way made it: never two of one name
            cmds.append(["sh", "-c", 'nmcli connection delete "$1" || :', "sh", name])
        else:
            j.nm.append(name)
        cmds += [cmd, ["nmcli", "connection", "up", name]]
    return cmds


def _ntp(servers, j, root, which):
    if not servers:
        return []
    if any(os.path.exists(P(root, d)) for d in ("usr/lib/systemd/system/systemd-timesyncd.service", "lib/systemd/system/systemd-timesyncd.service")):
        j.write("/etc/systemd/timesyncd.conf.d/twinax.conf", "[Time]\nNTP=" + " ".join(servers) + "\n")
        return [["systemctl", "restart", "systemd-timesyncd"]]
    for conf, unit in (("etc/chrony.conf", "chronyd"), ("etc/chrony/chrony.conf", "chrony")):
        p = P(root, conf)
        if os.path.exists(p):
            with open(p) as f:
                text = re.sub(r"(?m)^# twinax ntp\n(?:server .*\n)*", "", f.read())
            j.write("/" + conf, text.rstrip("\n") + "\n# twinax ntp\n" + "".join(f"server {x} iburst\n" for x in servers))
            return [["systemctl", "restart", unit]]
    return []


def _pending(root=None):
    return P(root, os.path.join(STATE, "firstboot", "pending.json"))


def apply(s, root=None, run=subprocess.run, which=shutil.which, say=print, journal=None):
    """Write the checked settings `s` through this machine's own tools; record the undo. -> list of what was done.
    The settings are kept as "pending" from before their files are written until every step went through: a run that
    failed half-way is tried again first, with its own record (Codex part 3, E16: its own unapplied file was then taken
    for the machine's existing setup, and the setup was skipped for good)."""
    s = check(s)
    j, did, cmds = journal or Journal(root), [], []
    b = backend(root, which, run) if s["cards"] else None
    if s["cards"] and not b:                           # before anything is kept: every later install tried it again and failed
        raise Bad("this machine has none of netplan, NetworkManager, systemd-networkd or ifupdown: its network is set "
                  "up by something twinax does not know; set it up there")
    os.makedirs(os.path.dirname(_pending(root)), exist_ok=True)
    with open(_pending(root) + ".part", "w") as f:
        json.dump(s, f)
    os.chmod(_pending(root) + ".part", 0o600)
    os.replace(_pending(root) + ".part", _pending(root))
    if s["cards"]:
        cmds += {"netplan": _netplan, "NetworkManager": _nm, "networkd": _networkd, "ifupdown": _ifupdown}[b](s, j)
        did.append(f"network through {b}: " + ", ".join(f"{n} {c['mode'] if c['mode'] == 'dhcp' else c['address']}" for n, c in s["cards"].items()))
    if s["hostname"] and s["hostname"] != os.uname().nodename:
        if which("hostnamectl") and (not root or root == "/"):
            j.hostname = j.hostname or os.uname().nodename        # the first run's name is the one an undo gives back
            cmds.append(["hostnamectl", "set-hostname", s["hostname"]])
        else:
            j.write("/etc/hostname", s["hostname"] + "\n")
        did.append(f"machine name {s['hostname']}")
    cmds += _ntp(s["ntp"], j, root, which)
    if s["ntp"]:
        did.append("NTP " + ", ".join(s["ntp"]))
    j.save()
    failed = []
    for c in cmds:
        rc, out = _run(run, c, 120)
        if rc:
            say(f"{' '.join(c[:3])}: {out.strip()[-200:]}")
            failed.append(" ".join(c[:3]))
    if failed:
        # not "done": the files were written and this machine's own tool refused to apply them. Before, the setup was
        # marked as done all the same, and every later install skipped it (audit 12-08, M78). The undo is recorded
        raise Bad(f"the settings were written and not applied ({'; '.join(failed)} failed): run the setup again "
                  f"(sudo {sys.executable} {os.path.abspath(__file__)}), or take them back (--undo, which also deletes the connection it made, with anything typed into it since)")
    if s["proxy"]:
        import l6g_proxy
        j.proxy = True
        j.save()                                              # written before it is set: an undo takes it off again
        did += l6g_proxy.apply(s["proxy"], root=root, run=run)
    with contextlib.suppress(FileNotFoundError):
        os.remove(_pending(root))                             # every step went through
    return did


def undo(root=None, run=subprocess.run):
    p = P(root, os.path.join(STATE, "firstboot", "undo.json"))
    try:
        with open(p) as f:
            u = json.load(f)
    except (OSError, ValueError):
        return ["nothing to undo"]
    did = []
    for name in u.get("nm") or []:
        _run(run, ["nmcli", "connection", "delete", name], 60)
        did.append(f"connection {name} removed")
    for path in u.get("created") or []:
        try:
            os.unlink(P(root, path))
            did.append(f"{path} removed")
        except OSError:
            pass
    for path, text in (u.get("changed") or {}).items():
        durable.write(P(root, path), text)
        did.append(f"{path} put back")
    failed = []
    if u.get("hostname"):
        rc, out = _run(run, ["hostnamectl", "set-hostname", u["hostname"]], 60)
        (did.append(f"machine name {u['hostname']} again") if not rc else failed.append(f"the machine name: {out.strip()[-120:]}"))
    if u.get("proxy"):
        try:
            import l6g_proxy
            did += l6g_proxy.apply("", root=root, run=run)
            did.append("the proxy taken off")
        except Exception as e:
            failed.append(f"the proxy: {e}")
    if failed:                                                # the record stays for another undo: never filed as done
        did.append("NOT put back: " + "; ".join(failed))
        return did
    with contextlib.suppress(FileNotFoundError):              # taken back: the next install does not set it again
        os.unlink(_pending(root))
    os.replace(p, p + ".done")
    return did


# ------------------------------------------------------------------ the questions, on a terminal
def ask(proposal, inp=input, out=print):
    """Every answer pre-filled with the proposal: Enter keeps it."""
    def q(text, default):
        a = inp(f"{text} [{default}]: ").strip() if default != "" else inp(f"{text} (Enter for none): ").strip()
        return a or default
    out("twinax lab: this machine's network is not set up yet. Enter keeps each proposal.")
    s = {"hostname": q("Machine name", proposal["hostname"]), "cards": {}, "dns": [], "ntp": [], "proxy": ""}
    names = [c["name"] for c in cards()] or list(proposal["cards"])
    for n in names:
        want = "dhcp" if n in proposal["cards"] else "off"
        m = q(f"Card {n}: dhcp, fixed or off", want).lower()
        if m.startswith("d"):
            s["cards"][n] = {"mode": "dhcp"}
        elif m.startswith("f") or m.startswith("s"):
            s["cards"][n] = {"mode": "static", "address": q(f"  {n} address with prefix (192.168.1.10/24)", ""),
                             "gateway": q(f"  {n} gateway", "")}
    s["dns"] = [x for x in re.split(r"[\s,]+", q("DNS servers (from DHCP when none)", "")) if x]
    s["ntp"] = [x for x in re.split(r"[\s,]+", q("NTP servers (the system's own when none)", "")) if x]
    s["proxy"] = q("Outbound proxy, like http://proxy.example:3128", "")
    return s


def main(argv, root=None, run=subprocess.run, which=shutil.which):
    if "--undo" in argv:
        for line in undo(root):
            print(line)
        return 0
    if "--check" in argv:
        done, by = configured(root, run, which)
        print(f"network set up by {by}" if done else "network not set up")
        return 0
    auto = "--if-needed" in argv                              # the installer's call (a person's plain run asks nothing of the mark)
    # an update applies nothing, nor does a first install run again on a machine that has a route or an address by now: the address typed
    # since, into the setup's own connection too, was taken away (Duet E-305, V-32)
    fresh = "--first-install" in argv and not os.path.exists(_done_mark(root)) and not _routed(root) and not _addressed(root, run, which)
    if auto and not fresh and os.path.exists(_pending(root)) and not os.path.exists(_done_mark(root)):
        # the settings stay for a run by hand; said once
        print("twinax first-boot setup: the network settings given at the install were never applied, and this machine's network is left as it is.\n"
              f"  To apply them now, over the network as it is: sudo {sys.executable} {os.path.abspath(__file__)}")
        _mark_done(root, "left as it was")
        return 0
    if os.path.exists(_pending(root)) and (not auto or fresh):     # written and not applied: again first
        try:
            with open(_pending(root)) as f:
                again = json.load(f)
            for line in apply(again, root, run=run, which=which, journal=Journal.load(root)):
                print(f"twinax first-boot setup (tried again): {line}")
        except (OSError, ValueError, Bad) as e:
            print(f"twinax first-boot setup: {e}")
            return 1
        _mark_done(root, "set up here (tried again)")
        return 0
    if auto and os.path.exists(_done_mark(root)):
        print("twinax first-boot setup: done on this machine before; left as it is")
        return 0
    if auto and "--first-install" not in argv:                # an update: an installed machine's network is never changed
        print("twinax first-boot setup: an update, not a first install; the network is left as it is")
        _mark_done(root, "update: left as it was")
        return 0
    done, by = configured(root, run, which)
    if done:
        print(f"twinax first-boot setup: the network is set up ({by}); left as it is")
        if auto:
            _mark_done(root, f"set up by {by}: left as it was")
        return 0
    proposal = defaults(root)
    s = proposal
    if sys.stdin.isatty() and "--auto" not in argv:
        while True:
            try:
                s = check(ask(proposal))
                break
            except Bad as e:
                print(f"  {e}; once more:")
    try:
        for line in apply(s, root, run=run, which=which):
            print(f"twinax first-boot setup: {line}")
    except Bad as e:
        print(f"twinax first-boot setup: {e}")
        return 1
    _mark_done(root, "set up here")                           # it ran: the next install leaves the machine as it is
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main(sys.argv[1:]))

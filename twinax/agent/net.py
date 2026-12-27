"""Bridges, VXLANs and taps of a twinax satellite (also used by the master for its side of a cross-machine network).

One VXLAN per lab network (the kernel refuses a second one with the same id and port): VNI from the spec (the same rule on
every machine), UDP 4789, `nolearning`, one all-zero FDB destination per peer machine: every frame goes to each of them,
from the address its route gives. Names are derived from what they carry: nb<vni> bridge, nx<vni>_0000 vxlan, nt<lab8><node><iface> tap (port_tap: a device still running on a tap of the name before step 6
keeps that one until its next start). Device configs and device MTUs are never touched; the VXLAN itself gets MTU 1500
(so a guest's 1500-byte frames cross it) and `df unset` unless the pair was probed to carry 1600-byte packets.
Python 3.10+ stdlib only. Every command goes through `run(cmd) -> (returncode, output)` so tests can fake the host."""
import json, logging, os, re, subprocess, time

import linkend, twinaxnames, outside
import l6f_ovsnet, l6f_swnet          # built-in switches and Open vSwitch networks (brief L6f)

VXLAN_PORT = 4789
NO_MAC = "00:00:00:00:00:00"      # the FDB entry every frame of a tunnel is sent by
OWNED = twinaxnames.OWNED      # only names this module makes itself (twinaxnames.py, the one place for names)


def _run(cmd, timeout=15):
    """(returncode, stdout+stderr); a missing tool is a failure, not an exception."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


bridge_name, vxlan_name, tap_name = twinaxnames.bridge, twinaxnames.vxlan, twinaxnames.tap


def port_tap(entry, iface):
    """The host interface of one port of a device: its lab's name, or the name it was started on before step 6 (the
    launcher marks such a running device `legacy_taps`; a tap cannot be renamed while QEMU holds it up, so it keeps the
    old one, with no gap, until the device is started again)."""
    if entry.get("legacy_taps"):
        return twinaxnames.legacy_tap(entry["node"], iface)
    return tap_name(entry["lab"], entry["node"], iface)


class Net:
    def __init__(self, run=_run, outside=None):
        self.run = run
        self.link_last = {}         # host interface -> the link values last applied there (the launcher keeps it on disk)
        self.peers = {}             # tunnel -> the machines it sends to, as last read or made (the sweep forks only when one goes)
        self.relays = {}            # an address behind the FEC relay -> the machine it stands for (the agent's fec_round)
        self.outside = outside      # tag -> the bridge this machine carries an outside network on, or None (outside.py)

    # ---- reading
    SYS_NET = "/sys/class/net"

    def links(self):
        """Names of every network device on this machine: the kernel's own list, read with no fork (every agent pass and
        every wiring read it: a start of `ip` each time; full review 12-06, B22). A stand-in runner (tests) is asked."""
        if self.run is _run:
            try:
                return set(os.listdir(self.SYS_NET))
            except OSError:
                pass
        rc, out = self.run(["ip", "-o", "link", "show"])
        found = (re.match(r"\d+:\s+([^:@\s]+)", l) for l in out.splitlines()) if rc == 0 else ()
        return {m.group(1) for m in found if m}

    def owned(self):
        """{"bridge": {...}, "vxlan": {...}, "tap": {...}}: the devices whose names say twinax made them."""
        names = self.links()
        return {k: {n for n in names if rx.fullmatch(n)} for k, rx in OWNED.items()}

    def bridge_of(self, dev):
        """The bridge `dev` is in, or None. On the master host the master's tunnels sit in its own bridges and the local
        agent's in nb<vni>: each side only removes the ones in its own kind of bridge."""
        rc, out = self.run(["ip", "-o", "link", "show", "dev", dev])
        m = re.search(r"\bmaster\s+(\S+)", out) if rc == 0 else None
        return m.group(1) if m else None

    def route_to(self, peer):
        """(local address, interface) that carries traffic to `peer`; (None, None) when there is no route."""
        rc, out = self.run(["ip", "-4", "-o", "route", "get", peer])
        if rc != 0:
            return None, None
        src, dev = re.search(r"\bsrc\s+(\S+)", out), re.search(r"\bdev\s+(\S+)", out)
        return (src.group(1) if src else None), (dev.group(1) if dev else None)

    def addrs(self, cap=None):
        """Global-unicast IPv4 addresses of interfaces that are up, minus the ones twinax made itself (loopback and link-local
        are not global scope). Nothing else is filtered: an address that is no use simply fails the peers' probe.
        All of them by default: the agent never probes its own address, and a cap of 16 left server-1's 18th (a VM bridge
        another member also has) out, so it pinged itself and that address won the path (12-14)."""
        rc, out = self.run(["ip", "-4", "-o", "addr", "show", "scope", "global", "up"])
        found = set()
        for line in out.splitlines() if rc == 0 else ():
            m = re.match(r"\d+:\s+([^:@\s]+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/", line)
            if m and not any(rx.fullmatch(m.group(1)) for rx in OWNED.values()):
                found.add(m.group(2))
        return sorted(found, key=lambda a: tuple(int(x) for x in a.split(".")))[:cap]

    def mtu_of(self, dev):
        rc, out = self.run(["ip", "-o", "link", "show", "dev", dev])
        m = re.search(r"\bmtu\s+(\d+)", out) if rc == 0 else None
        return int(m.group(1)) if m else None

    # ---- changing (every call is idempotent)
    def _up(self, name):
        """Is this interface switched on? True when that cannot be read (it is gone, or a test's): nothing to mend then."""
        try:
            with open(f"{self.SYS_NET}/{name}/flags") as f:
                return bool(int(f.read(), 16) & 1)
        except (OSError, ValueError):
            return True

    def ensure_bridge(self, name, existing=None, small=False):
        """A lab network's bridge, with the master's own settings (linkend.bridge_settings: one rule everywhere). `small`:
        the master says the network has fewer than three ports (net_ends 2): no learning delay."""
        if name in (self.links() if existing is None else existing):
            linkend.no_ipv6(name)
            linkend.no_host_arp(name)
            if self._up(name):
                return True                       # made whole; else an agent killed between the add and the "up" left it dark
        elif self.run(["ip", "link", "add", "name", name, "type", "bridge"])[0] != 0:
            return False
        linkend.no_ipv6(name)                     # before it is up: a tunnel on it gives it carrier at once
        linkend.no_host_arp(name)
        for key, vals in linkend.bridge_settings(small):
            for val in vals:                      # the first value this kernel takes
                if self.run(["sh", "-c", f"echo {val} > /sys/class/net/{name}/bridge/{key}"])[0] == 0:
                    break
        return self.run(["ip", "link", "set", "dev", name, "up"])[0] == 0

    def ensure_tap(self, name, bridge=None, existing=None):
        """A persistent tap QEMU/VPCS attaches to; on `bridge` when given, free-standing otherwise."""
        if name not in (self.links() if existing is None else existing):
            if self.run(["ip", "tuntap", "add", "dev", name, "mode", "tap"])[0] != 0:
                return False
        linkend.no_ipv6(name)
        if bridge:
            self.run(["ip", "link", "set", "dev", name, "master", bridge])
        else:
            self.run(["ip", "link", "set", "dev", name, "nomaster"])
        return self.run(["ip", "link", "set", "dev", name, "up"])[0] == 0

    def batch(self, cmds):
        """Several `ip` commands (each without its leading "ip") as ONE program start. A device's four taps were twelve
        starts of `ip`: 48 ms on member-mac and 31 ms of an 80 ms launch on server-1, 18 ms as one (2026-11-27). When the
        one call fails, each command is run on its own, as before, so whatever can be made is made and a failure is
        that command's alone. With a stand-in runner (tests) the commands are always run one by one."""
        cmds = [list(c) for c in cmds]
        if len(cmds) > 1 and self.run is _run:
            try:
                p = subprocess.run(["ip", "-batch", "-"], input="".join(" ".join(c) + "\n" for c in cmds), capture_output=True, text=True, timeout=15)
                if p.returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
        ok = True
        for c in cmds:
            ok = (self.run(["ip", *c])[0] == 0) and ok
        return ok

    def wait(self, names, timeout_s, pause_s=0.002):
        """Wait until every one of these devices exists (a QEMU that makes its own taps). -> the names still missing."""
        end = time.monotonic() + timeout_s
        while True:
            have = self.links()
            missing = [n for n in names if n not in have]
            if not missing or time.monotonic() >= end:
                return missing
            time.sleep(pause_s)

    def tap_cmds(self, name, bridge=None, existing=()):
        """The commands of ensure_tap, for batch()."""
        return ([] if name in existing else [["tuntap", "add", "dev", name, "mode", "tap"]]) + \
            [["link", "set", "dev", name, "master", bridge] if bridge else ["link", "set", "dev", name, "nomaster"], ["link", "set", "dev", name, "up"]]

    def ensure_veth(self, name, bridge, netns, peer, mac=None, existing=None, up=True):
        """A container's port: a pair whose one end (`name`, the name a tap of that port would have) is on `bridge` and whose
        other end is `peer` inside the container's network namespace, made before the container starts. A pair that is
        there is only put (back) on its bridge. `up` False = its cable is pulled (disconnect): the host end stays down, so
        the container sees no carrier, and it is never brought up on the way."""
        have = name in (self.links() if existing is None else existing)
        if have and self.run(["ip", "-n", netns, "link", "show", "dev", peer])[0] != 0:
            # the name is there but its other end is not in this container: the pair of an earlier run of it, whose
            # namespace is gone or going (the kernel takes it away a moment later). Kept, the new container had no
            # interface at all and was never wired again.
            self.run(["ip", "link", "del", "dev", name])
            have = False
        if not have:
            if self.run(["ip", "link", "add", name, "type", "veth", "peer", "name", peer, "netns", netns])[0] != 0:
                return False
            if mac:
                self.run(["ip", "-n", netns, "link", "set", "dev", peer, "address", mac])
            self.run(["ip", "-n", netns, "link", "set", "dev", peer, "up"])
        linkend.no_ipv6(name)                     # the host end, before it is up (the container's own IPv6 is its own)
        if bridge:
            if self.run(["ip", "link", "set", "dev", name, "master", bridge])[0] != 0:
                return False                      # a port on no network is not wired (review of B3, item 12)
        else:
            self.run(["ip", "link", "set", "dev", name, "nomaster"])
        return self.run(linkend.carrier_cmd(name, not up))[0] == 0

    def ensure_vxlan(self, vni, peers, bridge, df_unset=True, existing=None):
        """The tunnel of network `vni`, joined to `bridge` and sending to every one of `peers` (a machine it sends to
        already is never taken off here: that is the sweep's, which knows every device's). Returns the peers that are
        not connected: wired again at the next pass, which finishes what a failed step left."""
        name = vxlan_name(vni)
        have = self.links() if existing is None else existing
        new = name not in have
        known = [] if new else self.tunnel_peers(name)
        if known is None:                                # taken for "nobody", a machine that left was never taken off again
            return list(map(str, peers))
        known = set(known)
        failed, go = [], []
        for peer in map(str, peers):
            if peer not in known:
                local, dev = self.route_to(peer)
                if dev != "lo":                          # this machine itself is on its own bridge already
                    (go if local else failed).append(peer)
        if new and not go:
            return failed
        every = [*failed, *go, *(p for p in map(str, peers) if p in known)]
        if new:
            # an older agent's tunnels, one per machine: ours is refused while one is there
            for old in [n for n in have if n.startswith(name[:-4])]:
                if self.run(["ip", "link", "del", "dev", old])[0] != 0:
                    return every
                have.discard(old)
            # no `local`: each peer is sent to from the address its own route gives (a LAN and a VPN in one network)
            if self.run(["ip", "link", "add", name, "type", "vxlan", "id", str(int(vni)), "dstport", str(VXLAN_PORT),
                         "nolearning", "df", "unset" if df_unset else "inherit"])[0] != 0:
                return every
            have.add(name)
            self.run(["ip", "link", "set", "dev", name, "mtu", "1500"])                # frames of 1500 bytes must cross
        elif go and df_unset and self.run(["ip", "link", "set", "dev", name, "type", "vxlan", "df", "unset"])[0] != 0:
            return every                                 # made for machines that carry 1600 bytes, and this one does not
        linkend.no_ipv6(name)                            # before it is up
        # on its network, isolated and up, or it carries nothing (review of B3, item 12; audit 12-08, M56). Read from the
        # kernel, so a tunnel that is right starts no process; isolated is also how outside.flood knows a tunnel
        if (new or self.master_of(name) != bridge) and self.run(["ip", "link", "set", "dev", name, "master", bridge])[0] != 0:
            return every
        if not self.isolate(name) or ((new or not self.is_up(name)) and self.run(["ip", "link", "set", "dev", name, "up"])[0] != 0):
            return every
        for peer in go:
            if self.run(["bridge", "fdb", "append", NO_MAC, "dev", name, "dst", peer])[0] == 0:
                known.add(peer)
            else:
                failed.append(peer)
        self.peers[name] = known
        return failed

    def is_up(self, dev, sysfs="/sys/class/net"):
        """Is the interface administratively up (IFF_UP in its kernel flags)? Unknown counts as down."""
        try:
            with open(os.path.join(sysfs, dev, "flags")) as f:
                return bool(int(f.read().strip(), 16) & 1)
        except (OSError, ValueError):
            return False

    def master_of(self, dev, sysfs="/sys/class/net"):
        """The bridge `dev` is on (its kernel link), "" when none; read, never forked."""
        try:
            return os.path.basename(os.readlink(os.path.join(sysfs, dev, "master")))
        except OSError:
            return ""

    def tunnel_dst(self, name):
        """Where the tunnel sends everything (its all-zero FDB entries): the list of destination addresses, or None when it
        could not be read: that is never "to nobody" (readers 12-15, T4)."""
        rc, out = self.run(["bridge", "fdb", "show", "dev", name])
        return re.findall(rf"^{NO_MAC} dst (\S+)", out, re.M) if rc == 0 else None

    def tunnel_peers(self, name):
        """The machines the tunnel sends to (None: not read). An address behind the FEC relay is the machine it stands for;
        one that stands for none (left by an agent that died) is given as it is: nobody asks for it, so leave() removes it."""
        got = self.tunnel_dst(name)
        return None if got is None else [self.relays.get(d, d) for d in got]

    def set_tunnel_dst(self, name, peer, dst):
        """Make `dst` what the tunnel reaches `peer` by (the peer itself, or the FEC relay's address for it); its other
        peers are left alone. The new one is added before the old one goes: never a moment without. True when it is so."""
        cur = self.tunnel_dst(name)
        if dst not in (cur or ()) and self.run(["bridge", "fdb", "append", NO_MAC, "dev", name, "dst", dst])[0] != 0:
            return False
        for old in cur or ():
            if old != dst and self.relays.get(old, old) == peer:
                self.run(["bridge", "fdb", "del", NO_MAC, "dev", name, "dst", old])
        return cur is not None                           # not read: reached by it, an old one may still be there

    def isolate(self, name):
        """Split horizon: a frame that came in over a tunnel never leaves over another. Every machine on a network sends to every
        other one (full mesh), so relaying is never needed; with it three machines would be a loop of flooding bridges."""
        return self.run(["ip", "link", "set", "dev", name, "type", "bridge_slave", "isolated", "on"])[0] == 0

    def drop(self, name):
        return self.run(["ip", "link", "del", "dev", name])[0] == 0

    def set_mtu(self, dev, mtu):
        return self.run(["ip", "link", "set", "dev", dev, "mtu", str(int(mtu))])[0] == 0

    # ---- one device's wiring
    @staticmethod
    def names(entry):
        """Every device name this entry owns (taps, network bridges and their tunnels): what a sweep must keep."""
        keep = set()
        for p in entry.get("ports") or []:
            keep.add(port_tap(entry, p["iface"]))
            if p.get("net_vni"):
                keep.add(bridge_name(p["net_vni"]))
                if p.get("net_remotes"):
                    keep.add(vxlan_name(p["net_vni"]))
        return keep

    @staticmethod
    def tunnels_of(entries):
        """{tunnel: the machines it sends to}, over every device here: two devices of one network may name different ones
        (a live move's source never names its own target), so one device's list never takes another's away."""
        out = {}
        for e in entries:
            for p in e.get("ports") or []:
                if p.get("net_vni") and p.get("net_remotes"):
                    out.setdefault(vxlan_name(p["net_vni"]), set()).update(map(str, p["net_remotes"]))
        return out

    def wire(self, entry, mtu_of_peer=None):
        """Create what the device's ports need: taps, the network bridges and the VXLANs to every peer. Returns what could
        not be put in place (a peer a tunnel could not be made to, a cloud, a pair, a tap, an Open vSwitch port, a
        built-in switch's settings): the caller wires again next pass, never recording a device with a dead port as wired
        (full review 12-06, B3); [] when everything is in place."""
        have = self.links()
        failed, taps, made, joined, on_ovs = [], [], [], set(), []
        if l6f_ovsnet.release(self.run, [port_tap(entry, p["iface"]) for p in entry.get("ports") or [] if p.get("net_ovs") is None]) is None:
            failed.append("ovs")                          # a tap still on OVS and OVS did not answer: wired again later
        for p in entry.get("ports") or []:
            br = None
            if p.get("outside"):                                  # a cable to the real world: the machine's bridge for its tag
                br = self.outside(p["outside"]) if self.outside else None
                if not br:
                    logging.getLogger("twinax-agent").warning("device %s/%s port %s: this machine has no bridge for the outside network %r",
                                                            str(entry.get("lab"))[:8], entry.get("node"), p["iface"], p["outside"])
                    failed.append(f"outside {p['outside']}")
            if p.get("net_vni") and (p.get("net_ovs") is None or p.get("net_remotes")):   # an OVS network uses one only for its tunnels
                br = bridge_name(p["net_vni"])
                if self.ensure_bridge(br, have, small=p.get("net_ends") == 2):
                    have.add(br)
                else:
                    failed.append(br)                    # its network's bridge could not be made (item 12)
                peers = p.get("net_remotes") or []
                if peers:
                    big = all((mtu_of_peer or {}).get(peer) == 1600 for peer in peers)
                    failed += self.ensure_vxlan(p["net_vni"], peers, br, df_unset=not big, existing=have)
            tap = port_tap(entry, p["iface"])
            if p.get("net_ovs") is not None and p.get("net_vni"):   # an Open vSwitch network: the port goes on its OVS bridge
                on_ovs.append((p, tap, br if p.get("net_remotes") else None))
                br = None
            if br and (OWNED["bridge"].fullmatch(br) or outside.CLOUD_RE.fullmatch(br)):
                joined.add(br)
            if entry.get("type") in ("docker",) + l6f_swnet.ETHERNET:   # a container's (or a built-in switch's) port is one end of a pair, the other is inside it
                ns = twinaxnames.unit(entry["lab"], entry["node"])        # the container's own name (ctr.name_of)
                if self.ensure_veth(tap, br, ns, f"eth{int(p['iface'])}", p.get("mac"), have, up=not (p.get("link") or {}).get("down")):
                    have.add(tap)
                else:
                    failed.append(tap)
            else:
                taps += self.tap_cmds(tap, br, have)             # all the device's taps: one start of `ip`, not three each
                have.add(tap)
                made.append(tap)
        for tap in made:             # host IPv6 off before they are up: a tap QEMU made itself is there already (own start)
            linkend.no_ipv6(tap)
        if taps and not self.batch(taps):
            failed.append("taps")
        for tap in made:             # and on the ones the batch made (no carrier until the device opens them)
            linkend.no_ipv6(tap)
        log = logging.getLogger("twinax-agent")
        for p, tap, uplink in on_ovs:
            for err in l6f_ovsnet.attach(self.run, p["net_vni"], tap, p["net_ovs"], uplink, self.links):
                log.warning("device %s/%s port %s: %s", str(entry.get("lab"))[:8], entry.get("node"), p["iface"], err)
                failed.append(f"ovs {tap}")
        for err in l6f_swnet.configure(entry, self.run):  # a built-in switch: its ports on its bridge, their VLANs
            log.warning("device %s/%s: %s", str(entry.get("lab"))[:8], entry.get("node"), err)
            failed.append("switch")
        done = self.apply_links(entry)
        failed += [f"link values of port {p['iface']}" for p in entry.get("ports") or []
                   if p.get("link") is not None and int(p["iface"]) not in done]     # item 12: reported, never dropped
        failed += [f"link-local frames on {br}" for br in self.reflood(joined)]
        return failed

    @staticmethod
    def said(failed):
        """What wire() could not connect, in the user's words (the journal has the names)."""
        out = []
        for f in failed:
            why = f"its cloud \"{f[8:]}\" could not be made on this machine" if f.startswith("outside ") else \
                "Open vSwitch did not take its port" if f.startswith("ovs") else \
                "the quality or stop of a cable could not be set" if f.startswith("link") else "one of its cables could not be connected"
            out += [why] if why not in out else []
        return "not connected yet: " + ", ".join(out) + ". It is tried again by itself"

    def reflood(self, bridges=None):
        """LACP and pause frames (what a stock kernel's bridge refuses) carried between every port of these bridges (all of
        this module's and the clouds' when None): outside.flood, one tc filter per port and group address, the bridge's ports
        listed and its filters applied under one lock per bridge (two devices wired onto it at once). Logged, never raised:
        a bridge without it carries everything else as before."""
        if bridges is None:
            bridges = self.owned()["bridge"] | {n for n in self.links() if outside.CLOUD_RE.fullmatch(n)}
        bad = []
        for br in sorted(bridges):
            for cmd in outside.flood(br, self.run):
                logging.getLogger("twinax-agent").warning("bridge %s: link-local frames not carried: %s", br, " ".join(cmd[:8]))
                bad.append(br)
        return sorted(set(bad))

    def apply_links(self, entry):
        """The link values the master sent with each port (stop, conditioning), made true on its host interface. A port
        with no `link` is left as it is. -> {iface: linkend.sig of what was applied}; a tc error is logged, never raised."""
        done, bad = {}, {}
        if not hasattr(self, "link_last"):
            self.link_last = {}
        for p in entry.get("ports") or []:
            want = p.get("link")
            dev = port_tap(entry, p["iface"])
            if want is None:
                last = self.link_last.pop(dev, None)
                if last:                              # its link was cut or re-made: what it applied leaves the wire
                    old = {**last, "conditioning": last.get("conditioning")}
                    for err in linkend.apply(dev, {"stopped": False, "down": False,
                                                   "conditioning": {"on": False} if old.get("conditioning") is not None else None},
                                             self.run, prev=old)["errors"]:
                        logging.getLogger("twinax-agent").warning("device %s/%s: %s", str(entry.get("lab"))[:8], entry.get("node"), err)
                    if old.get("down"):
                        # a pulled QEMU cable is put back by the launcher (QMP set_link); until it says so the port's
                        # "pulled" stays written down here, across agent restarts too (review 2 of part 6, finding 1)
                        self.link_last[dev] = {"stopped": False, "down": True, "conditioning": None}
                        if not hasattr(self, "unpull"):
                            self.unpull = {}
                        self.unpull.setdefault((entry.get("lab"), int(entry.get("node") or 0)), set()).add(int(p["iface"]))
                continue
            got = linkend.apply(dev, want, self.run)          # all of it: wiring runs only when a port changed
            if not got["errors"] and not linkend.verify(dev, want, self.run):
                got["errors"].append(f"{dev} does not show the link values after they were applied")    # reported as not done
            self.link_last[dev] = want
            for err in got["errors"]:
                logging.getLogger("twinax-agent").warning("device %s/%s: %s", str(entry.get("lab"))[:8], entry.get("node"), err)
            if not got["errors"]:
                done[int(p["iface"])] = linkend.sig(want)
            else:
                bad[int(p["iface"])] = linkend.why_not(got["errors"])
        if not hasattr(self, "link_done"):
            self.link_done, self.link_bad = {}, {}
        self.link_bad[(entry.get("lab"), int(entry.get("node") or 0))] = bad        # and why a port has not the values it should
        self.link_done[(entry.get("lab"), int(entry.get("node") or 0))] = done      # what the report says is true here
        return done

    def carrier(self, dev):
        """1 when a process holds the tap (or a veth's other end is up), from the kernel; 0 when it cannot be read."""
        try:
            with open(f"/sys/class/net/{dev}/carrier") as f:
                return int(f.read().strip() or 0)
        except (OSError, ValueError):
            return 0

    def sweep(self, keep, tunnels=None):
        """Remove every twinax-named device that no desired entry owns, and from the tunnels that stay every machine that is
        no longer on their network (`tunnels`: see leave). Returns the names removed. A tap of the name before
        step 6 that a process still holds (carrier 1) is never removed: if the launcher's look at who holds it was wrong,
        that would cut a running device (review 2 of part 6, finding 3)."""
        gone, owned = [], self.owned()                           # listed once (it was once per kind: B22)
        for kind in ("vxlan", "tap", "bridge"):                  # tunnels and taps first: a bridge must be empty-ish to go
            for name in sorted(owned[kind] - keep):
                br = self.bridge_of(name) if kind == "vxlan" else None
                if br and not OWNED["bridge"].fullmatch(br):      # the master's own tunnel (agent on the master host): not ours
                    continue
                if kind == "tap" and twinaxnames.parse_tap(name) is None and self.carrier(name) == 1:
                    logging.getLogger("twinax-agent").warning("%s: not removed, a process still holds it", name)
                    continue
                if self.drop(name):
                    gone.append(name)
                    self.peers.pop(name, None)
        self.leave(tunnels or {})
        return gone

    def leave(self, tunnels):
        """Take off each tunnel every machine that is no longer on its network (`tunnels`: tunnels_of every entry). Safe
        while a start is wiring, which only ever adds machines an entry names: held back until no start ran, a machine
        whose address changed was sent every frame twice for as long as another device's image was copied (T2)."""
        for name, want in tunnels.items():
            for peer in sorted(self.peers.get(name, set()) - want):
                there = self.tunnel_dst(name)
                if there is not None and all(self.run(["bridge", "fdb", "del", NO_MAC, "dev", name, "dst", d])[0] == 0
                                             for d in there if self.relays.get(d, d) == peer):
                    self.peers[name].discard(peer)               # one that could not go is tried again at the next pass

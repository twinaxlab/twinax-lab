"""Every name twinax gives to something on a machine, built and read back in one place (engine spec, section 9: "names.py the
one place for names"; called twinaxnames so that no installed package of the same name can stand in for it). The master and
every agent import this same file: what one side names, the other can read.

    unit(lab, node)                 twinax-<lab8>-<node>              a device twinax's builder runs (a systemd service)
    scope(tenant, lab, node)        twinax-<tenant>-<lab8>-<node>.scope   a device the master runs under a scope
    eve_tap(tenant, node, iface)    vunl<tenant>_<node>_<iface>     a port of such a device (the older name form)
    eve_bridge(tenant, net)         vnet<tenant>_<net>              a network of such a device (the older name form)
    tap(lab, node, iface)           nt<lab8><node:02x><iface:02x>   a port of a device twinax's builder runs (unique per lab)
    legacy_tap(node, iface)         nt<node>_<iface>                the name before engine step 6: no lab in it, so two labs with the
                                                                    same node number on one machine shared it. A device that
                                                                    runs on it keeps it until its next start (launcher)
    bridge(vni)                     nb<vni>                         a network on an agent
    vxlan(vni)                      nx<vni>_0000                    that network's tunnel to the other machines
    console_port(tenant, node)      32768 + 128 x tenant + node     a device's console as it was numbered before A2: the master now
                                                                    hands one out per device (consoleports.py), this number first
    pair(port)                      (port - 32768) / 128, remainder the (user, node) a port was once made from: what is made
                                                                    unique per device on a machine (loopback ends, MACs) comes from it
    OWNED                           what an agent's sweep may remove: only names it makes itself

Linux allows 15 characters in an interface name; every name above fits for any node id below MAX_NODE and any VNI.
"""
import re, zlib

MAX_NODE = 255                # a lab's device numbers (the tap name has two hex digits for it)
MAX_TENANT = 255              # 32768 + 128 x 255 + 127 = 65535, the last port there is
# a lab id is kept as its lab file has it, capitals included, and a unit's name carries its first eight characters as they
# are: every pattern that reads one back takes either case (audit 12-08, M5: a lab with a capital-letter id had units
# no sweep recognised, and several parts refused its id outright). A tap's name is lower-case by construction (tap()).
UNIT_RE = re.compile(r"twinax-([0-9a-fA-F]{8})-(\d+)\.service")
SCOPE_RE = re.compile(r"twinax-(\d+)-([0-9a-fA-F]{8})-(\d+)\.scope")
TAP_RE = re.compile(r"nt([0-9a-f]{8})([0-9a-f]{2})([0-9a-f]{2})")
OWNED = {"bridge": re.compile(r"nb\d+"), "vxlan": re.compile(r"nx\d+_\d{4}"), "tap": re.compile(r"nt\d+_\d+|nt[0-9a-f]{12}")}
MAX_IFACE = 255               # two hex digits in the tap name (IOL's ids go to 63, QEMU's to the type's maximum)
# every host interface twinax makes, as shell globs (networkd's Name=, dhcpcd's denyinterfaces): lab networks, their tunnels and
# taps, clouds (nc<crc> and its u/p/r ends), the OVS uplinks (l6f_ovsnet), and on the master the device web access and lab
# browser links (web.py). Digits first after the prefix, so no card's name (eno1, enp1s0, wlo1) can match. ny: the other end of
# a same-machine nx an agent before 12-15 made; it stays until that network is rewired (re-audit 12-14, E2-N6)
HOST_GLOBS = ("nb[0-9]*", "nx[0-9]*", "ny[0-9]*", "nt[0-9a-f]*", "nc[0-9a-f]*", "nu[0-9]*", "nv[0-9]*", "no[0-9]*",
              "evm[0-9a-f]*", "evh[0-9a-f]*", "eg[0-9a-f]*", "evpbrowser0")


ID_SEED_FILE = "/var/lib/twinax/data/id-seed"    # the server's, written once (install.sh) and kept by backups
_seed = []


def id_seed(path=None):
    """The word this server's device ids (machine uuid, cloud-init instance) are derived from: "twinax", or the one its
    data says (a server converted from an earlier layout keeps its devices' identities). Read once; only a missing file
    is "twinax": a file that cannot be read, or holds no single word (cut by a power loss), raises and caches nothing (a
    guess would give every device a new identity and run its first boot again)."""
    if path is not None or not _seed:
        try:
            with open(path or ID_SEED_FILE) as f:
                got = f.read().strip()
        except FileNotFoundError:
            got = "twinax"
        if not re.fullmatch(r"[a-z]{1,16}", got):
            raise ValueError(f"{path or ID_SEED_FILE} holds no device id seed ({got[:20]!r}): put back the word it held")
        word = got
        if path is not None:
            return word
        _seed.append(word)
    return _seed[0]


def unit(lab, node):
    return f"twinax-{str(lab)[:8]}-{int(node)}"


def parse_unit(name):
    """'twinax-<lab8>-<node>.service' -> (lab8, node), or None for any other name."""
    m = UNIT_RE.fullmatch(str(name))
    return (m.group(1), int(m.group(2))) if m else None


def scope(tenant, lab, node):
    return f"twinax-{tenant}-{str(lab)[:8]}-{node}.scope"


def parse_scope(name):
    """'twinax-<tenant>-<lab8>-<node>.scope' -> (tenant, lab8, node), or None."""
    m = SCOPE_RE.fullmatch(str(name))
    return (int(m.group(1)), m.group(2), int(m.group(3))) if m else None


def eve_tap(tenant, node, iface):
    return f"vunl{int(tenant)}_{int(node)}_{int(iface)}"


def eve_bridge(tenant, net):
    return f"vnet{int(tenant)}_{int(net)}"


def tap(lab, node, iface):
    """The lab's first 8 hex digits are in the name (as in the unit's name), so the same node number in two labs on one
    machine never shares a tap. 14 characters, fixed width, read back by parse_tap."""
    n, i = int(node), int(iface)
    if not (0 <= n <= 255 and 0 <= i <= MAX_IFACE):
        raise ValueError(f"no tap name for node {n} port {i}: node numbers go to 255 and ports to {MAX_IFACE}")
    return f"nt{str(lab)[:8].lower()}{n:02x}{i:02x}"


def parse_tap(name):
    """'nt<lab8><node><iface>' -> (lab8, node, iface), or None (a legacy name carries no lab)."""
    m = TAP_RE.fullmatch(str(name))
    return (m.group(1), int(m.group(2), 16), int(m.group(3), 16)) if m else None


def legacy_tap(node, iface):
    return f"nt{int(node)}_{int(iface)}"


def bridge(vni):
    return f"nb{int(vni)}"


def vxlan(vni):
    """The tunnel of network `vni` to every other machine on it: one, the kernel takes no second one with the same network
    id and port (re-audit 12-14, E2-N4). Agents before it made one per machine, with a hash of its address here."""
    return f"nx{int(vni)}_0000"                                                  # <= 15 characters for any VNI


def console_port(tenant, node):
    return 32768 + 128 * int(tenant) + int(node)


def pair(port):
    """The (user, node) console port `port` is the old number of: two devices never share a port, so never a pair. What a
    machine needs unique per device (a serial link's loopback end, a multi-part device's wiring, a MAC) is made from it,
    and for a device on its old number it is what it was before (no running device's wiring or MAC changes)."""
    return divmod(int(port) - console_port(0, 0), 128)

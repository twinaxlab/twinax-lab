"""Open vSwitch networks on a machine (brief L6f, inventory #35): the agent's side of l6f_ovs.py.

A port whose entry carries `net_ovs` (its network is of type ovs) is put on the OVS bridge no<vni> instead of the Linux
bridge nb<vni>; the bridge gets the network's settings (controller, OpenFlow versions, fail mode, STP) every time the
port is wired, so a change made in the lab reaches running devices. When devices on other machines are on the same
network, the network's tunnels stay where they always are (nb<vni>, split horizon between tunnels, no loops) and one veth
pair joins the two bridges (nu<vni> on nb<vni>, nv<vni> on no<vni>): the OVS bridge then sees the rest of the network
through one port, and its controller programs only what is on this machine.

OVS keeps its bridges across reboots in its own database: the sweep removes ours (no<vni>) when no wanted device uses
them, and never touches a bridge of another name. Nothing here runs on a machine without ovs-vsctl. Every command goes
through `run(cmd) -> (returncode, output)` so tests can fake the host. Python 3.10+ stdlib only."""
import os, re, shutil, threading, time

VSCTL = "ovs-vsctl"
BRIDGE_RE = re.compile(r"no(\d+)")
UPLINK_RE = re.compile(r"nu(\d+)")
_have = {}


# A controller target, the same pattern as the master's l6f_ovs.TARGET (a test keeps them equal). Only a whole token of
# these forms reaches ovs-vsctl's argv: the lab file is hostile input (import, move-in, the compatible API), and a looser token
# ("--", "del-br", "add-port") would chain more root commands onto the one ovs-vsctl call.
TARGET = re.compile(r"^(tcp|ssl):([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\]):(\d{1,5})$|^(ptcp|pssl):(\d{1,5})(:[0-9A-Fa-f.:\[\]]+)?$", re.ASCII)


def is_target(token):
    """A controller address OVS takes (tcp:/ssl:<host>:<port>, ptcp:/pssl:<port>[:<address>]), port 1 to 65535."""
    m = TARGET.fullmatch(token) if isinstance(token, str) else None
    # a listening port on loopback only, as the master checks (E2-12); local() opens a bare one on 127.0.0.1
    return bool(m) and 0 < int(m.group(3) or m.group(5)) < 65536 and m.group(6) in (None, ":127.0.0.1", ":[::1]")


def local(token):
    """A bare listening target (ptcp:6653) bound to 127.0.0.1: ovs-vswitchd would otherwise listen on every address."""
    m = TARGET.fullmatch(token)
    return f"{token}:127.0.0.1" if m and m.group(4) and not m.group(6) else token


def present(which=shutil.which):
    """Is OVS's command line here (checked once per process)?"""
    if "v" not in _have:
        _have["v"] = bool(which(VSCTL))
    return _have["v"]


def available(run, which=shutil.which):
    """For caps: OVS is installed and its database answers."""
    return bool(which(VSCTL)) and run([VSCTL, "--timeout=3", "show"])[0] == 0


def bridge_name(vni):
    return f"no{int(vni)}"


def uplink_names(vni):
    """(the end on the Linux bridge nb<vni>, the end on the OVS bridge no<vni>)."""
    return f"nu{int(vni)}", f"nv{int(vni)}"


def bridge_cmd(vni, settings):
    """One ovs-vsctl call: the bridge (made if missing) with the network's settings."""
    br, s = bridge_name(vni), settings or {}
    cmd = [VSCTL, "--timeout=5", "--may-exist", "add-br", br, "--", "set", "Bridge", br,
           f"fail_mode={'secure' if s.get('fail_mode') == 'secure' else 'standalone'}",
           f"stp_enable={'true' if s.get('stp') else 'false'}"]
    protos = [p for p in s.get("protocols") or [] if re.fullmatch(r"OpenFlow1[0-5]", str(p))]
    cmd += ["--", "set", "Bridge", br, "protocols=" + ",".join(protos)] if protos else ["--", "clear", "Bridge", br, "protocols"]
    ctl = [local(str(t)) for t in s.get("controller") or [] if is_target(t)]
    cmd += ["--", "set-controller", br, *ctl] if ctl else ["--", "del-controller", br]
    return cmd


# True once a sweep found none of our bridges or uplinks left and nothing has been attached since: the agent's every pass
# then forks no ovs-vsctl and no second `ip link` while no lab uses OVS (integration review 12-06, item 9). False at start:
# the first pass looks once, for what an earlier run of the agent left.
# Since the full review 12-06 (B8) it is kept for the wanted set it was swept for ("keep": the OVS ports of the wanted
# devices): a machine running an OVS lab forked list-br and list-ports on every pass; now only when that set changes, a
# device is attached, or a delete failed.
_CLEAN = {"v": False, "keep": None}
# after OVS did not answer, it is asked again no sooner than this: a machine with ovs-vsctl and no running database forks
# nothing on an idle pass either (third review 12-06, item 6); an attach asks at once
RETRY_S = 30
_DOWN = {"until": 0.0}
# {host interface: when it is looked at again}: a port still on OVS after its del-port waits RETRY_S alone; the other
# devices and the sweep go on (sixth review 12-06, item 3: one stuck port held every one of them back)
_STUCK = {}
_STUCK_LOCK = threading.Lock()              # devices start in threads of their own: every use of _STUCK under it (review 7, 3)
SYS_NET = "/sys/class/net"


def attach(run, vni, dev, settings, linux_bridge=None, links=None):
    """Put host interface `dev` (a tap, or a veth's host end) on the network's OVS bridge, with its settings; with
    `linux_bridge` (the network also reaches other machines) the two bridges are joined. -> [errors]."""
    _CLEAN["v"] = False                      # before the first command: a bridge half made is still looked for
    with _STUCK_LOCK:
        _STUCK.pop(dev, None)                # this interface only: another one stuck on OVS keeps its own wait (B23)
    errors = []
    left = _DOWN["until"] - time.monotonic()
    if left > 0:                             # OVS did not answer a moment ago: not a 5 s timeout per port on every pass, inside
        return [f"Open vSwitch did not answer; asked again in {int(left) + 1} s"]   # the launcher's pass (review of B3, item 2)
    rc, out = run(bridge_cmd(vni, settings))
    if rc != 0:                              # OVS did not take it: nobody asks it again for RETRY_S
        _DOWN["until"] = time.monotonic() + RETRY_S
        return [f"the Open vSwitch bridge of this network could not be made: {out.strip()[-160:]}"]
    _DOWN["until"] = 0.0                     # it answered: asked at once next time
    br = bridge_name(vni)
    rc, out = run([VSCTL, "--timeout=5", "--may-exist", "add-port", br, dev])
    if rc != 0:                              # on the bridge of the network its cable was on before: moved, in one change (Duet A-707)
        rc, out = run([VSCTL, "--timeout=5", "--if-exists", "del-port", dev, "--", "add-port", br, dev])
    if rc != 0:
        errors.append(f"{dev} could not be put on {br}: {out.strip()[-160:]}")
    # every step's answer counts: a port or a link left down, or a link on no bridge, carried nothing while the wiring
    # was called done, and devices on two machines could not reach each other (Codex part 3, A18). A step that failed
    # is said, and the wiring is tried again
    def step(cmd, what):
        rc, out = run(cmd)
        if rc != 0:
            errors.append(f"{what}: {str(out).strip()[-160:]}")
    step(["ip", "link", "set", "dev", dev, "up"], f"{dev} could not be brought up")
    if linux_bridge:
        nu, nv = uplink_names(vni)
        have = links() if links else set()
        if nu not in have:
            if run(["ip", "link", "add", nu, "type", "veth", "peer", "name", nv])[0] != 0:
                errors.append(f"the link between {linux_bridge} and {br} could not be made")
                return errors
        step(["ip", "link", "set", "dev", nu, "master", linux_bridge], f"{nu} could not be put on {linux_bridge}")
        step(["ip", "link", "set", "dev", nu, "up"], f"{nu} could not be brought up")
        step(["ip", "link", "set", "dev", nv, "up"], f"{nv} could not be brought up")
        rc, out = run([VSCTL, "--timeout=5", "--may-exist", "add-port", br, nv])
        if rc != 0:
            errors.append(f"{nv} could not be put on {br}: {out.strip()[-160:]}")
    return errors


def ours(run):
    """{OVS bridge name: [its ports]} of the bridges this module makes (no<vni>), or None when OVS did not answer (its
    database not up yet after a boot, or restarting): nothing known, never "none of ours" (second review 12-06, item 3)."""
    if time.monotonic() < _DOWN["until"]:
        return None
    rc, out = run([VSCTL, "--timeout=5", "list-br"])
    got = {} if rc == 0 else None
    for br in out.split() if rc == 0 else ():
        if BRIDGE_RE.fullmatch(br):
            rc, ports = run([VSCTL, "--timeout=5", "list-ports", br])
            if rc != 0:                          # a bridge whose ports are not known: nothing known (review 3, item 4)
                got = None
                break
            got[br] = ports.split()
    if got is None:
        _DOWN["until"] = time.monotonic() + RETRY_S
    return got


def on_ovs(dev):
    """Is this host interface a port of an Open vSwitch datapath now? The kernel's own answer (its master is ovs-system),
    with no fork, and true whatever OVS's database is doing."""
    try:
        return os.path.basename(os.readlink(os.path.join(SYS_NET, dev, "master"))) == "ovs-system"
    except OSError:
        return False


def release(run, devs):
    """Take these host interfaces off our OVS bridges (their port is no longer on an OVS network): a tap enslaved to OVS
    cannot be put on a Linux bridge. Costs nothing on a machine without OVS, nor when none of them is on OVS (the
    kernel says). -> the interfaces taken off, or None when one is on OVS and OVS did not answer: the caller wires again
    later (third review 12-06, item 4)."""
    if not present():
        return []
    with _STUCK_LOCK:
        waiting = dict(_STUCK)
    gone = [d for d in waiting if not on_ovs(d)]
    devs = {d for d in devs if on_ovs(d)}
    now = time.monotonic()
    with _STUCK_LOCK:
        for d in gone:
            _STUCK.pop(d, None)               # it left OVS since: nothing more to wait for
        ask = {d for d in devs if _STUCK.get(d, 0.0) <= now}
    if not devs:
        return []
    if not ask:
        return None                           # each of them waits its own RETRY_S: no fork (review 5, item 4)
    have = ours(run)
    if have is None:
        return None
    out = []
    for br, ports in have.items():
        for p in ports:
            if p in ask:
                run([VSCTL, "--timeout=5", "--if-exists", "del-port", br, p])
                out.append(p)
    # the kernel has the last word: a del-port that timed out (vswitchd restarting), or an OVS port on none of our
    # bridges, is wired again later (review 4, item 3), that interface alone asked again after RETRY_S (review 6, item 3)
    still = {d for d in ask if on_ovs(d)}
    with _STUCK_LOCK:
        for d in still:
            _STUCK[d] = now + RETRY_S
    return None if still or ask != devs else out


def wanted(entries):
    """The VNIs of every OVS network a wanted device here is on."""
    return {int(p["net_vni"]) for e in entries for p in e.get("ports") or [] if p.get("net_ovs") is not None and p.get("net_vni")}


def sweep(run, entries, links=None):
    """Remove our OVS bridges (and their uplink pairs) that no wanted device uses, and on the bridges kept, the ports whose
    interface is gone (a device stopped while others stay on that network: OVS kept its port for ever). -> names removed."""
    if not present():
        return []
    keep, gone = wanted(entries), []
    sig = frozenset((str(e.get("lab")), str(e.get("node")), str(p.get("iface")), int(p["net_vni"])) for e in entries
                    for p in e.get("ports") or [] if p.get("net_ovs") is not None and p.get("net_vni"))
    if _CLEAN["v"] and _CLEAN.get("keep") == sig:
        return []
    left, have = 0, ours(run)
    if have is None:                         # OVS did not answer: looked at again next pass, the clean mark untouched
        return gone
    for br, ports in have.items():
        if int(BRIDGE_RE.fullmatch(br).group(1)) not in keep:
            if run([VSCTL, "--timeout=5", "--if-exists", "del-br", br])[0] == 0:
                gone.append(br)
            else:
                left += 1
            continue
        for p in ports:                      # its interface gone from the kernel: a port nothing will ever use (B23)
            if not os.path.exists(os.path.join(SYS_NET, p)):
                if run([VSCTL, "--timeout=5", "--if-exists", "del-port", br, p])[0] == 0:
                    gone.append(p)
                else:
                    left += 1
    if links is None:                        # asked without a list (the package's removal): the kernel's own
        def links():
            try:
                return os.listdir(SYS_NET)
            except OSError:
                return ()
    for name in sorted(links()):
        m = UPLINK_RE.fullmatch(name)
        if m and int(m.group(1)) not in keep:
            if run(["ip", "link", "del", "dev", name])[0] == 0:
                gone.append(name)
            else:
                left += 1
    _CLEAN["v"], _CLEAN["keep"] = not left, sig
    return gone

"""The built-in switching nodes on a machine (brief L6f): what the launcher and the wiring do for them.

Ethernet switch and hub: a network namespace of their own named like a container's (twinaxnames.unit, so the sweep of
namespaces left by stopped devices, launcher._sweep_containers, removes theirs too), holding one Linux bridge `br0`. Each
port is a veth pair made by the wiring exactly as a container's port is (net.ensure_veth): the host end carries the
port's usual tap name and sits on the lab network (bridge or eBPF cable), the other end is eth<port> inside, on br0. So
every frame is switched by the kernel (no process on the packet path), and stopping the device (its namespace going)
takes every port with it.
  switch: VLAN filtering on br0; each port access (one VLAN, untagged), trunk (tagged VLANs, one native VLAN untagged)
          or dot1q-tunnel (qinq: an access port whose frames, tagged or not, cross the trunks inside an 802.1ad tag; the
          bridge then speaks 802.1ad on every trunk). MAC learning as any switch, ageing 300 s.
  hub:    no VLANs, no learning on any port and ageing 0: every frame is repeated on every other port (ageing 0 alone let
          the kernel learn and switch unicast on some versions: full review 12-06, B12; learning off alone kept what a
          port learnt between its `up` and the setting for 300 s: its review, item 17).
  both:   link-local group frames that a bridge may pass (LLDP, 802.1X, ...) are passed (group_fwd_mask); STP is off, so
          BPDUs of the devices cross as on a cable. The kernel never lets a bridge forward pause frames or LACP.

FR and ATM switches have no Ethernet port and no namespace: their unit's process (l6f_swrun.py) is the switch.

Every command goes through `run(cmd) -> (returncode, output)` so tests can fake the host. Python 3.10+ stdlib only."""
import hashlib, json, os, shutil, signal, sys, tempfile

import twinaxnames

ETHERNET = ("ethswitch", "ethhub")
SERIAL = ("frswitch", "atmswitch")
ALL = ETHERNET + SERIAL
BR = "br0"
NETNS_DIR = "/run/netns"
READY = "l6f-switch.ready"        # the runner's {pid, sha of the settings it runs by}: written once its SIGHUP handler is in
CONF = "l6f-switch.json"          # in the device's folder: what its runner needs (name, kind, ports, table, links)
RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "l6f_swrun.py")
ENTRY = "/usr/bin/env"            # as the launcher starts every unit's program (the service context on SELinux systems)
GROUP_FWD = "0xfff8"              # every link-local group a bridge may forward (the kernel refuses bits 0-2: STP, pause, LACP)
AGEING_CS = 30000                 # 300 s, in the hundredths of a second the kernel counts in


def ns_of(e):
    return twinaxnames.unit(e["lab"], e["node"])


def available(which=shutil.which):
    """Can this machine run the built-in switching nodes? iproute2's `ip` and `bridge` (every distro ships them)."""
    return bool(which("ip") and which("bridge"))


def bridge_args(kind, qinq=False):
    """The `ip link add br0 type bridge ...` options of a switch or a hub."""
    common = ["stp_state", "0", "mcast_snooping", "0", "group_fwd_mask", GROUP_FWD]
    if kind == "ethhub":                    # ageing 0 as well as learning off: a frame between the port's `up` (ensure_veth)
        return ["vlan_filtering", "0", "ageing_time", "0", *common]     # and `learning off` is never kept (review, item 17)
    return ["vlan_filtering", "1", "vlan_protocol", "802.1ad" if qinq else "802.1Q", "vlan_default_pvid", "1",
            "ageing_time", str(AGEING_CS), *common]


def _write_conf(e, wd):
    kind = e["type"]
    sw = e.get("sw") or {}
    conf = {"kind": kind, "name": str(e.get("name") or ""), "ports": int(sw.get("ports") or e.get("ethernet") or 0),
            "map": sw.get("map") or [], "links": sw.get("links") or [], "ns": ns_of(e) if kind in ETHERNET else None}
    data = json.dumps(conf, sort_keys=True).encode()
    path = os.path.join(wd, CONF)
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return None                  # unchanged: never rewritten, so its runner is never told for nothing (review B4)
    except OSError:
        pass
    try:
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path)
    except OSError as err:
        try:
            os.remove(path + ".tmp")
        except OSError:
            pass
        return f"its settings file cannot be written: {err}"
    return None


def conf_sha(wd):
    """The settings file's hash (what its runner writes in READY once it took it), None when it cannot be read."""
    try:
        with open(os.path.join(wd, CONF), "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()
    except OSError:
        return None


def write(e, wd):
    """A running FR or ATM switch's settings file, rewritten only when its map or cables changed. -> None, or why not."""
    return _write_conf(e, wd) if e.get("type") in SERIAL else None


def tell(e, wd, kill=os.kill, proc="/proc"):
    """Its runner told to take the settings file when what it runs by is not what the file says (full review 12-06, B11
    and its review, item 4). The runner writes READY ({pid, sha}) after its SIGHUP handler is in place and again after
    each reload: no READY, or one whose process is not this switch's runner, = it is starting (it reads the file itself),
    so nothing is sent; a HUP to an interpreter still starting ended it. The signal goes to that pid itself, no
    `systemctl kill` (whose option for the main process was renamed in systemd 252: older ones refused it, item 1). -> "done" (it runs by the file),
    "wait" (starting, or told and not answered yet), or why it could not be told."""
    sha = conf_sha(wd)
    try:
        with open(os.path.join(wd, READY)) as f:
            ready = json.load(f)
        pid = int(ready["pid"])
        with open(os.path.join(proc, str(pid), "cmdline"), "rb") as f:
            argv = f.read().split(b"\0")
    except (OSError, ValueError, KeyError, TypeError):
        return "wait"
    if os.path.join(wd, CONF).encode() not in argv:
        return "wait"                        # a stale READY: the runner restarts and reads the file itself
    if ready.get("sha") == sha:
        return "done"
    try:
        kill(pid, signal.SIGHUP)
    except OSError as err:
        return f"its new settings could not be given to it: {err}"
    return "wait"


def prepare(e, wd, run):
    """Before the device's unit starts: its runner's file and, for the Ethernet kinds, a fresh namespace with its bridge
    (what an earlier run of it left is removed first). -> None, or why it cannot be made."""
    kind = e["type"]
    sw = e.get("sw") or {}
    try:
        os.unlink(os.path.join(wd, READY))  # an earlier run's: the new runner writes its own once it can take a reload
    except FileNotFoundError:
        pass
    why = _write_conf(e, wd)
    if why:
        return why
    if kind not in ETHERNET:
        return None
    ns = ns_of(e)
    if os.path.exists(os.path.join(NETNS_DIR, ns)):
        run(["ip", "netns", "del", ns])
    rc, out = run(["ip", "netns", "add", ns])
    if rc != 0:
        return f"its network namespace could not be made: {out.strip()[-160:]}"
    for cmd in (["link", "set", "dev", "lo", "up"], ["link", "add", BR, "type", "bridge", *bridge_args(kind, bool(sw.get("qinq")))],
                ["link", "set", "dev", BR, "up"]):
        rc, out = run(["ip", "-n", ns, *cmd])
        if rc != 0:
            run(["ip", "netns", "del", ns])
            return f"its switch could not be made ({' '.join(cmd[:3])}): {out.strip()[-160:]}"
    return None


def command(e, wd, port, listen_all):
    """The unit's command: the runner (console, and for FR/ATM the switching itself)."""
    return [sys.executable, RUNNER, os.path.join(wd, CONF), "0.0.0.0" if listen_all else "127.0.0.1", str(int(port))]


def stop_post(e):
    """The unit's ExecStopPost: its namespace (and with it every port of the switch) is removed when the unit ends, by a
    stop or a crash, even while the agent is away. `-`: a namespace already gone is not a failure of the unit."""
    return f"-{ENTRY} ip netns delete {ns_of(e)}"


def cleanup(e, run):
    ns = ns_of(e)
    if os.path.exists(os.path.join(NETNS_DIR, ns)):
        run(["ip", "netns", "del", ns])


# ---------------------------------------------------------------- the ports' VLANs
def want_vlans(setting):
    """A port's VLAN setting (l6f_switches: {"mode", "vlan" | "allowed" + "native"}) -> [(lo, hi, pvid_untagged)]."""
    s = setting or {"mode": "access", "vlan": 1}
    if s.get("mode") in ("access", "qinq"):
        return [(int(s["vlan"]), int(s["vlan"]), True)]
    native = int(s.get("native") or 1)
    out = []
    for lo, hi in s.get("allowed") or [[1, 4094]]:
        lo, hi = int(lo), int(hi)
        if lo <= native <= hi:                         # the native VLAN is its own entry: untagged, the port's PVID
            if lo < native:
                out.append((lo, native - 1, False))
            if native < hi:
                out.append((native + 1, hi, False))
        else:
            out.append((lo, hi, False))
    out.append((native, native, True))
    return sorted(out)


def _expand(ranges):
    return {(v, flag) for lo, hi, flag in ranges for v in range(lo, hi + 1)}


def read_vlans(text):
    """`bridge -c -j vlan show` (both JSON shapes iproute2 has used) -> {port: [(lo, hi, pvid_untagged)]}. A VLAN that is the
    PVID but tagged (or untagged without being the PVID) reads as not what we set, so it is set again."""
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return {}
    rows = data.items() if isinstance(data, dict) else ((r.get("ifname"), r.get("vlans") or []) for r in data if isinstance(r, dict))
    out = {}
    for name, vlans in rows:
        got = []
        for v in vlans or []:
            flags = set(v.get("flags") or [])
            lo = int(v.get("vlan"))
            hi = int(v.get("vlanEnd") or lo)
            got.append((lo, hi, "PVID" in flags and "Egress Untagged" in flags, ("PVID" in flags) != ("Egress Untagged" in flags)))
        out[name] = got
    return out


def vlan_cmds(port, have, want):
    """`bridge -batch` lines that make port `port` carry exactly `want` ([(lo, hi, pvid_untagged)]); [] when it does."""
    clean = [(lo, hi, f) for lo, hi, f, odd in have] if not any(x[3] for x in have) else None
    if clean is not None and _expand(clean) == _expand(want):
        return []
    out = [f"vlan del dev {port} vid {lo}" + (f"-{hi}" if hi > lo else "") for lo, hi, *_ in have]
    for lo, hi, flag in want:
        out.append(f"vlan add dev {port} vid {lo}" + (f"-{hi}" if hi > lo else "") + (" pvid untagged" if flag else ""))
    return out


def _batch(run, tool, ns, lines):
    """Several `ip`/`bridge` lines as one program start (a file of commands: `-batch`), then each on its own when the batch
    failed or its file could not be written (a full disk), so whatever can be set is set and each failure is its own line.
    -> [errors]."""
    if not lines:
        return []
    path = None
    try:
        fd, path = tempfile.mkstemp(prefix="l6f-", suffix=".batch")
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(lines) + "\n")
        if run([tool, "-n", ns, "-batch", path])[0] == 0:
            return []
    except OSError:
        pass
    finally:
        try:
            if path:
                os.remove(path)
        except OSError:
            pass
    errors = []
    for line in lines:
        rc, out = run([tool, "-n", ns, *line.split()])
        if rc != 0:
            errors.append(f"{tool} {line}: {out.strip()[-120:]}")
    return errors


def configure(e, run):
    """After the wiring made the ports (veth pairs into the namespace): each one on br0 and up, and on the switch each
    port's VLANs as its setting says. Idempotent: only what differs is changed. -> [errors] (logged by the caller)."""
    if e.get("type") not in ETHERNET:
        return []
    ns = ns_of(e)
    ports = [int(p["iface"]) for p in e.get("ports") or []]
    if e["type"] == "ethhub":                          # a hub learns nothing: every frame to every other port (B12); set
        lines = [f"link set dev {BR} type bridge ageing_time 0"]     # ageing 0 too (a hub made before it had 300 s): the
        lines += [l for i in ports for l in (f"link set dev eth{i} master {BR}",          # port is up already (ensure_veth
                                             f"link set dev eth{i} type bridge_slave learning off flood on",   # brings it up),
                                             f"link set dev eth{i} up")]                  # so what it learnt before is never kept
    else:
        lines = [f"link set dev eth{i} master {BR} up" for i in ports]                                              # a dot1q-tunnel port added or removed while it runs: the trunks'
        qinq = bool((e.get("sw") or {}).get("qinq"))   # tag follows (it was set at its start only; B11)
        lines.append(f"link set dev {BR} type bridge vlan_protocol {'802.1ad' if qinq else '802.1Q'}")
    errors = _batch(run, "ip", ns, lines)
    if e["type"] != "ethswitch" or not ports:
        return errors
    rc, out = run(["bridge", "-n", ns, "-c", "-j", "vlan", "show"])
    have = read_vlans(out) if rc == 0 else {}
    lines = []
    for p in e.get("ports") or []:
        name = f"eth{int(p['iface'])}"
        lines += vlan_cmds(name, have.get(name, []), want_vlans(p.get("vlan")))
    return errors + _batch(run, "bridge", ns, lines)

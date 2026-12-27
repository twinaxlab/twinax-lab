"""twinax live channel: the lab engine over REST and a WebSocket.

    GET  /lab/live?lab=/x.yaml           snapshot {version, lab}
    POST /lab/op  {lab, op, cid}         apply one op -> event
    WS   /ws?lab=/x.yaml&v=<last seen>    hello, catch-up (events or snapshot), then every event live

Socket frames are JSON text. Client -> server: {"type":"op","op":{...},"cid":"..."} and {"type":"ping"}.
Server -> client: hello, snapshot, event, reload, presence, ack, error, pong.
"""
import contextlib, json, logging, os, random, re, socket, sys, threading, time
import uuid as _uuid

import clusterspec, core, engine, labconvert, labpath, l6f_labmeta, l6f_ovs, l6f_switches, links, unl
from core import Fail, EXTRA_ROUTES, need_lab
from term import ws_handshake, ws_send, ws_recv

clients = {}                  # lab file path -> set of Client
clients_lock = threading.Lock()
RUNTIME = {}                  # op name -> fn(lab, op, user, cookie) -> extra event fields (filled by the runtime part)


def lab_file(user):
    lab = need_lab(user)
    path = os.path.normpath(core.LABS + lab)
    if not path.startswith(core.LABS + "/") or not labpath.is_lab(path):
        raise Fail(400, "bad lab path")
    if not os.path.exists(path):
        raise Fail(404, f"lab {lab} not found")
    return path


def can_edit(user):
    """The role "user" runs labs, never changes them; nor an account the open lab's own list lets only look or run (rights per
    lab: lab_level, set by the dispatcher). A route about another lab or a folder passes the user without it (labs.may_change)."""
    if user.get("role") == "user":
        raise Fail(403, "your role can run labs but not change them")
    if user.get("lab_level"):
        raise Fail(403, user["lab_say"])


# What an op's field is, by its name, in every op (each op uses these names the same way): checked before the op is read,
# so a malformed op is a 400 naming its field, never a 500 from deep inside a verb (a `link` whose ends were not objects
# answered 500 from check_ports). A name not listed is left to its op's own checks.
def _whole(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, float):                        # 2.0 is 2; 1.5 is not a whole number (int() would quietly make it 1)
        return v.is_integer()
    try:
        int(v)
        return True
    except (TypeError, ValueError, OverflowError):
        return False


def _number(v):                                     # a string only as a whole number: int() reads it too (add_node)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v == v and v not in (float("inf"), float("-inf"))
    return isinstance(v, str) and _whole(v)


OP_FIELDS = (({"id", "node", "network", "iface", "count", "visibility"}, "a whole number", _whole),
             ({"left", "top"}, "a number", _number),
             ({"a", "b", "attrs"}, "an object", lambda v: isinstance(v, dict)),
             ({"nodes"}, "a list of whole numbers", lambda v: isinstance(v, list) and all(_whole(x) for x in v)),
             ({"items"}, "a list of objects", lambda v: isinstance(v, list) and all(isinstance(x, dict) for x in v)),
             ({"name", "template", "image", "icon", "iface_name", "type", "kind", "data"}, "text",
              lambda v: isinstance(v, (str, int, float)) and not isinstance(v, bool)),
             ({"all", "here", "first"}, "true or false", lambda v: isinstance(v, (bool, int)) and v in (0, 1)))


def op_shape(op):
    """Fail(400) when a field of the op (or of a cable end a/b, or of an item) is not what its name says. None counts as
    left out: each op says itself what it cannot do without."""
    kind = op["op"]
    def check(d, where):
        for k, v in d.items():
            for names, what, ok in OP_FIELDS:
                if k in names and v is not None and not ok(v):
                    raise Fail(400, f"{kind}: {where}{k} must be {what}")
    check(op, "")
    for k in ("a", "b"):
        check(op.get(k) or {}, f"{k}.")
    for i, it in enumerate(op.get("items") or []):
        check(it, f"items[{i}].")
    if op.get("count") is not None and int(op["count"]) > MAX_NODE_ID:
        raise Fail(400, f"{kind}: count must be at most {MAX_NODE_ID}")
    if kind == "set_node":                          # written into the lab as attribute values
        for k, v in (op.get("attrs") or {}).items():
            if isinstance(v, (dict, list)):
                raise Fail(400, f"set_node: attrs.{k} must be text or a number")


def do_op(path, op, user, cookie):
    """Apply one op: runtime ops (start, add_node...) go through RUNTIME; lab edits through the engine, and
    interfaces of running nodes are rewired live to match the edited file."""
    if not isinstance(op, dict) or not op.get("op"):
        raise Fail(400, "op missing")
    if not isinstance(op["op"], str):
        raise Fail(400, "op must be the name of an operation")
    if op["op"] not in RUN_OPS:                      # role "user" may run labs, not change them
        can_edit(dict(user, lab_level=None))     # the lab's own list: judged below by this op's own lab
    policy = sys.modules.get("policy")               # rights per lab, by the lab this op is on (the canvas's socket, a run's
    labs = getattr(core, "LABS", None)              # steps, an image commit)
    if policy is not None and hasattr(policy, "lab_refusal") and labs and str(path).startswith(labs + "/"):
        why = policy.lab_refusal(user.get("username", ""), str(path)[len(labs):], "run" if op["op"] in RUN_OPS else "edit")
        if why:
            raise Fail(403, why)
    op_shape(op)
    if user.get("role") != "admin" and any(str(op.get(k) or "").startswith("udp:") for k in ("type", "cloud")):
        raise Fail(403, "a UDP tunnel cloud opens a port on the server: an administrator adds it")   # audit 12-13, E2-04
    try:
        lab = engine.get(path)
    except FileNotFoundError:
        raise Fail(404, "This lab was renamed, moved or deleted: open it again from the list of labs")
    except (OSError, Fail):
        raise
    except Exception as e:                       # damaged by hand: its line and reason, as opening it says them
        raise Fail(409, f"This lab's file cannot be read: {e}")
    with lab.lock:
        why = l6f_labmeta.refusal(lab.tree, op)      # a locked lab: its devices run, nothing in it changes
    if why:
        raise Fail(409, why)
    fn = RUNTIME.get(op["op"])
    udp = next((str(op[k]) for k in ("type", "cloud") if str(op.get(k) or "").startswith("udp:")), None)
    try:
        if fn:
            return fn(lab, op, user, cookie)
        wiring = op["op"] in WIRING_OPS
        if op["op"] in ("delete_node", "set_node", "attach", "link"):
            need_known(lab)
        if op["op"] in ("delete_node", "set_node"):
            check_running(lab, op, remote_running(lab))
        if op["op"] in ("attach", "link"):
            check_ports(lab, op, remote_running(lab))
            fill_iface_names(lab, op, user, cookie)
        if udp:
            allow_udp(lab.tree.getroot().get("id"), udp)      # an administrator's (above): this lab's starts may open it
        ev = lab.apply(op, user["username"], check=lambda tree: check_port_count(tree, op))   # under the lab's lock
        if op["op"] in ("serial_link", "serial_unlink"):
            say_serial_late(lab, ev["op"], user["username"])
        if op["op"] == "delete_node":
            node_deleted(lab.tree.getroot().get("id"), int(op.get("id")))
        if wiring:
            refresh_cluster(lab, user["tenant"], cookie)      # devices on members: their ports (taps, tunnels) follow the file
        return ev
    except unl.OpError as e:
        raise Fail(e.code, e.msg)


def serial_late(lab):
    """{node id: [interface ids]}: the serial ports of the running devices whose cable is not the one drawn now. A device
    joins its serial cables at its start only (its runner opens them), so one drawn or deleted while it runs counts from its
    next start (final audit, Duet A-312: it was listed "Up" and nothing passed). Read from what its machine was told."""
    view = unl.view(lab.tree)
    want = lambda n: {int(i): (int(f["remote_id"]), int(f.get("remote_if") or 0)) for i, f in (n.get("interfaces") or {}).items()
                      if f.get("type") == "serial" and str(f.get("remote_id") or "0") != "0"}
    cl, out = _cluster(), {}
    if cl is None or not any(n.get("type") in clusterspec.SERIAL_TYPES + ("frswitch", "atmswitch") for n in view["nodes"].values()):
        return out
    lab_id = lab.tree.getroot().get("id")
    up = remote_running(lab)
    for mid in {cl.CTL.placement.member_of(lab_id, n) for n in up} - {None}:
        for e in cl.CTL.desired.get(mid)["devices"]:
            n = int(e["node"])
            if e["lab"] != lab_id or n not in up or n not in view["nodes"] or e.get("type") not in clusterspec.SERIAL_TYPES + ("frswitch", "atmswitch"):
                continue
            has = {int(k["iface"]): (int(k["peer"]), int(k["peer_iface"])) for v in e.values() if isinstance(v, dict) for k in v.get("links") or ()}
            now = want(view["nodes"][n])
            ports = sorted(i for i in {*has, *now} if has.get(i) != now.get(i))
            if ports:
                out[n] = ports
    return out


def say_serial_late(lab, op, by):
    try:
        late = serial_late(lab)
        ends = {int(op[s]["node"]): int(op[s]["iface"]) for s in ("a", "b")}
        if not set(ends) & remote_running(lab):
            return
        names = [node_name(lab, n) for n, i in ends.items() if i in late.get(n, ())]      # none: it is as they started with it
        who, one = " and ".join(names), len(names) == 1
        lab.emit({"op": "serial_late", "ports": {str(n): p for n, p in late.items()},
                  "said": "" if not names else f"{who} {'uses' if one else 'use'} this serial cable from {'its' if one else 'their'} next start" if op["op"] == "serial_link"
                  else f"{who} {'keeps' if one else 'keep'} the deleted serial cable until {'its' if one else 'their'} next start"}, by)
    except Exception:
        logging.exception("a serial cable's wait for the next start not said")


# ------------------------------------------------------------------ runtime
RUN_OPS = {"start", "stop", "wipe", "reload"}
WIRING_OPS = {"attach", "detach", "link", "unlink", "delete_network", "delete_node"}
LOCKED_WHILE_RUNNING = {"ram", "cpu", "image", "ethernet", "console",          # read when the device starts:
                        "serial", "nvram", "idlepc", "qemu_arch", "qemu_nic", "qemu_options", "uuid"}   # never out of step with it
_iface_names = {}             # (lab path, node id, template) -> {iface id: name}
POWER_PARALLEL = 4
STOP_PARALLEL = 16


def need_known(lab):
    """Fail 409 when what runs of this lab (an engine lab or its id) cannot be told now: after a service start until the
    agents report, or while one that may still run its devices is silent (cluster.Controller.unknown; A1-03)."""
    cl = _cluster()
    if cl is None or not hasattr(cl.CTL, "unknown"):
        return
    lab_id = lab.tree.getroot().get("id") if hasattr(lab, "tree") else lab
    try:
        why = cl.CTL.unknown(lab_id)
    except Exception as e:                       # unreadable is never "nothing runs"
        why = f"what runs could not be read ({e}): try again"
    if why:
        raise Fail(409, why)


def remote_running(lab, wanted_only=False):
    """Node ids of this lab running on a cluster member that answers (the members' reports); empty on a single machine.
    `wanted_only`: only those still on their member's wanted list (one being stopped there is not "already running")."""
    cl = _cluster()
    if cl is None:
        return set()
    lab_id = lab.tree.getroot().get("id")
    return set(cl.CTL.running_remote(lab_id, wanted_only=True) if wanted_only else cl.CTL.running_remote(lab_id))


def remote_unavailable(lab):
    """{node id: reason}: devices on a member that does not answer. The lab still opens; they show like stopped."""
    cl = _cluster()
    return cl.CTL.unavailable(lab.tree.getroot().get("id")) if cl else {}


def node_name(lab, nid):
    return (unl.view(lab.tree)["nodes"].get(int(nid)) or {}).get("name", f"node {nid}")


def check_running(lab, op, running):
    kind = op.get("op")
    try:
        nid = int(op.get("id"))
    except (TypeError, ValueError):
        return
    first = f"stop {node_name(lab, nid)} first"
    if nid not in running:
        if kind not in ("delete_node", "set_node") or not _starting_now(lab, nid):
            return
        first = f"{node_name(lab, nid)} is starting: wait until it runs, then stop it first"   # review of C10, item 4
    if kind == "delete_node":
        raise Fail(409, first)
    if kind == "set_node" and LOCKED_WHILE_RUNNING & set(op.get("attrs") or {}):
        raise Fail(409, f"{first} to change " + ", ".join(sorted(LOCKED_WHILE_RUNNING & set(op["attrs"]))))


def _starting_now(lab, nid):
    """A start or reload of the device asked and not finished (placement.in_flight): what it runs as is being decided, so
    its hardware may not change and it may not be deleted under it (review of C10, item 4)."""
    import placement
    return placement.in_flight(lab.tree.getroot().get("id"), nid)


PORTS_MAX = 128                # a device's ports: what the inspector offers; a type may say less (interfaces.max)
IOL_GROUPS_MAX = 16            # IOL numbers a port group + 16 * unit: 16 groups at most


def _has_port(node, iface, count):
    """Port `iface` is among the ones `count` gives this device (IOL: groups of four, numbered group + 16 * unit; the
    types qemu, docker and vpcs: 0..count-1). None for a type whose numbering is not known here: not judged."""
    t = node.get("type")
    if t == "iol":
        return iface % 16 < count and iface // 16 < clusterspec.IOL_GROUP
    if t in ("qemu", "docker", "vpcs"):
        return 0 <= iface < count
    return None


def _serial_cabled(tree, nid):
    """A serial cable at either end of node `nid` (a serial cable is a remote_id on both devices' interfaces)."""
    return any(i.get("type") == "serial" and str(i.get("remote_id") or "0").isdigit() and int(i.get("remote_id") or 0)
               and (n.get("id") == str(nid) or i.get("remote_id") == str(nid))
               for n in tree.getroot().iter("node") for i in n.findall("interface"))


def check_port_count(lab, op):
    """The ports a device has and the cables on them always agree (F19, review 2026-12-02).
    * set_node ethernet: a whole number within the type's bound (never a range built from what was sent); never below a
      port that has a cable; on an IOL device, never while it has a serial cable (its serial ports are numbered after its
      Ethernet groups, so any change would move them).
    * attach / link: never to a port past the device's count (a reduction that committed first would leave that cable on
      a removed port).
    `lab` is a Lab or its tree: engine.Lab.apply runs this under the lab's lock, on the tree it is about to change, so a
    reduction and a cable can never both pass on what the other has not written yet."""
    tree = getattr(lab, "tree", lab)
    view = None
    attrs = op.get("attrs") or {}
    if op.get("op") == "set_node" and "serial" in attrs:            # IOL serial groups: same rules as its Ethernet groups
        try:
            nid, ser = int(op.get("id")), int(str(attrs["serial"]).strip())
        except (TypeError, ValueError):
            raise Fail(400, "the number of serial port groups is a whole number")
        view = unl.view(tree)
        node = view["nodes"].get(nid) or {}
        name = node.get("name") or f"node {nid}"
        if node.get("type") != "iol":
            raise Fail(400, f"{name}: only an IOL device has a serial port count (a Dynamips router's come from its modules)")
        eth = clusterspec._int(attrs.get("ethernet", node.get("ethernet")), 1)
        if not 0 <= ser <= IOL_GROUPS_MAX - eth:
            raise Fail(400, f"{name}: Ethernet and serial groups share 16 numbers: 0 to {IOL_GROUPS_MAX - eth} serial groups")
        if str(ser) != str(node.get("serial") or 0) and _serial_cabled(tree, nid):
            raise Fail(409, f"{name} has serial cables: remove the serial cables first, then change its serial groups")
    if op.get("op") == "set_node" and "ethernet" in attrs:
        try:
            nid, count = int(op.get("id")), int(str(attrs["ethernet"]).strip())
        except (TypeError, ValueError):
            raise Fail(400, "the number of ports is a whole number")
        view = unl.view(tree)
        node = view["nodes"].get(nid) or {}
        # IOL: Ethernet and serial groups share the 16 group numbers (twinax's own add gives a device two serial groups)
        top = IOL_GROUPS_MAX - clusterspec._int(attrs.get("serial", node.get("serial")), 0) if node.get("type") == "iol" else PORTS_MAX
        try:
            import devtypes, enginetypes
            top = min(top, int(((devtypes.type_of(enginetypes.STORE, node).get("interfaces") or {}).get("max")) or top))
        except Exception:
            pass
        if not 1 <= count <= top:
            raise Fail(400, f"the number of ports is 1 to {top}")
        name = node.get("name") or f"node {nid}"
        if node.get("type") == "iol" and str(count) != str(node.get("ethernet")):
            if _serial_cabled(tree, nid):
                raise Fail(409, f"{name} has serial cables: remove the serial cables first, then change its Ethernet groups")
        cut = sorted((f.get("name") or str(i)) for i, f in (node.get("interfaces") or {}).items()
                     if f.get("network_id") and (f.get("type") or "ethernet") == "ethernet" and _has_port(node, int(i), count) is False)
        if cut:
            raise Fail(409, f"{name} has cables on {', '.join(cut)}: remove them first, or keep more ports")
    elif op.get("op") in ("attach", "link"):
        ends = [op] if op["op"] == "attach" else [op.get("a") or {}, op.get("b") or {}]
        for e in ends:
            if (e.get("type") or "ethernet") != "ethernet":
                continue
            try:
                nid, iface = int(e.get("node")), int(e.get("iface"))
            except (TypeError, ValueError):
                continue
            view = view or unl.view(tree)
            node = view["nodes"].get(nid) or {}
            count = clusterspec._int(node.get("ethernet"), 0)
            if count and _has_port(node, iface, count) is False:
                raise Fail(409, f"{node.get('name') or f'node {nid}'} has {count} ports: port {iface} is not one of them")
    elif op.get("op") == "serial_link":            # the serial side of the same rule: a group change and a cable never
        for e in (op.get("a") or {}, op.get("b") or {}):   # both pass on stale trees, in either order (review ar22, 1)
            try:
                nid, iface = int(e.get("node")), int(e.get("iface"))
            except (TypeError, ValueError):
                continue
            view = view or unl.view(tree)
            node = view["nodes"].get(nid) or {}
            # IOL only: a Dynamips router's serial, ATM and POS ports come from its modules (set_slots), not a count
            if node.get("type") == "iol" and iface not in clusterspec.serial_ports(node):
                raise Fail(409, f"{node.get('name') or f'node {nid}'} has no serial port {iface}: give it more serial groups first")


def check_ports(lab, op, running):
    """A cable to a port a running device was not started with (past its interface count) needs that device stopped:
    said before anything changes. Within the count a cable never needs a restart (the device has every port already)."""
    ends = [op] if op.get("op") == "attach" else [op.get("a") or {}, op.get("b") or {}] if op.get("op") == "link" else []
    view = None
    for e in ends:
        try:
            nid, iface = int(e.get("node")), int(e.get("iface"))
        except (TypeError, ValueError):
            continue
        if nid not in running:
            continue
        view = view or unl.view(lab.tree)
        node = view["nodes"].get(nid) or {}
        eth = _port_count(node)
        if node.get("type") == "dynamips":                # its ports are its slots' modules', never a count
            try:
                node = dyn_view(lab, view)["nodes"].get(nid) or {}
                have = clusterspec.dyn_ifaces(node) + clusterspec.dyn_ifaces(node, "serial")
            except clusterspec.SpecError as err:
                raise Fail(409, str(err))
            if iface not in have and iface not in (node.get("interfaces") or {}):
                raise Fail(409, f"{node.get('name') or f'node {nid}'} has no such port: stop it and put the module with that port in its slot first")
            continue
        have = clusterspec.iol_ifaces(eth) if node.get("type") == "iol" else range(eth)
        if iface not in have and iface not in (node.get("interfaces") or {}):
            raise Fail(409, f"{node.get('name') or f'node {nid}'} was started with {eth} ports: stop it first to cable a port past them")


def iface_names(lab, nid, user, cookie):
    node = unl.view(lab.tree)["nodes"].get(int(nid))
    if not node:
        raise Fail(400, f"no node {nid}")
    if l6f_switches.is_builtin(node):                 # e0.., s0.., a0..: twinax's own names
        return l6f_switches.iface_names(node)
    key = (lab.path, int(nid), node.get("template"), node.get("ethernet"))
    if node.get("type") == "dynamips":                # a router's modules bring ports of their own (final audit A-08)
        import decc_routes
        el = next((n for n in lab.tree.getroot().iter("node") if n.get("id") == str(int(nid))), None)
        key += (tuple(sorted(decc_routes.current(el).items())) if el is not None else (),)
    if key not in _iface_names:
        lab.flush()
        ifs = (core.eve(f"/api/labs{need_lab(user)}/nodes/{int(nid)}/interfaces", cookie).get("data") or {}).get("ethernet") or {}
        items = ifs.items() if isinstance(ifs, dict) else enumerate(ifs)
        _iface_names[key] = {int(k): v.get("name") for k, v in items}
    return _iface_names[key]


def fill_iface_names(lab, op, user, cookie):
    ends = [op] if op["op"] == "attach" else [op.get("a") or {}, op.get("b") or {}]
    for e in ends:
        if not e.get("iface_name") and e.get("node") is not None:
            e["iface_name"] = iface_names(lab, e["node"], user, cookie).get(int(e.get("iface", -1)))
            if not e["iface_name"]:
                raise Fail(400, f"{node_name(lab, e['node'])} has no interface {e.get('iface')}")


def targets(lab, op):
    if op.get("all"):
        return sorted(unl.view(lab.tree)["nodes"])
    ids = op.get("nodes") if op.get("nodes") is not None else [op.get("node")]
    try:
        return [int(i) for i in ids]
    except (TypeError, ValueError):
        raise Fail(400, "node, nodes or all is required")


_lab_by = {}                  # (tenant, lab id) -> (lab, user name) of the last power op: where a crash is reported
_inflight, _inflight_lock = {}, threading.Lock()      # lab id -> {node: verb}: what was asked and is not done yet (the API's `settled`)


# ---------------------------------------------------------------- readiness (engine step 5c)
# A device is ready when its own console said so in its current boot (the recorder looks for its type's line). That moment
# becomes one event per boot and one measurement: here for devices this server's recorder holds (looked at once a second),
# and from a member's report for the others (cluster hook). Nothing in here makes a device ready by time.
_ready_seen = {}                                     # (lab id, node) -> the boot (or the figure) already announced


def _measures():
    import measure
    return measure.store(os.path.join(core.DATA, "engine", "measure.json"))      # one Store, one lock, for every writer


def ready_seen(lab_id, node, seconds, mark, machine=None, late=None):
    """`mark` names the boot this readiness belongs to: said once per boot. -> True when it was news.
    `late`: the recorder's word that this moment is not the device's time to ready (something was typed into it, or part
    of its boot was not seen). The device is ready all the same; the event then carries no time and nothing is measured
    (the VPCS rows of measure.json were such moments: its prompt after a key). After a restart of this service every
    ready device is announced once more: its moment is already measured (the store keeps the marks) and adds nothing."""
    key = (lab_id, int(node))
    if _ready_seen.get(key) == mark:
        return False
    _ready_seen[key] = mark
    try:
        ORDER.ready(lab_id, int(node))               # its slot in the ordered start is free: the next device may go
    except Exception:
        logging.exception("ordered start not told that %s/%s is ready", lab_id, node)
    try:
        rel = core.lab_paths({lab_id}).get(lab_id)
        if not rel:
            return True
        lab = engine.get(core.LABS + rel)
        nd = unl.view(lab.tree)["nodes"].get(int(node)) or {}
        said = {"ready_late": str(late)} if late else {"ready_s": round(float(seconds), 3)}
        emit_state(lab, {"op": "state", "node": int(node), "state": "ready", **said}, "engine")
        _ready_hooks(lab_id, int(node), mark)
        if late:
            return True
        import devtypes, enginetypes
        t = devtypes.type_of(enginetypes.STORE, nd)
        mid = machine or clusterspec.MASTER
        row = (t["id"], str(nd.get("image") or ""), mid, devtypes.builder_for(t, mid))
        _measures().add(*row, ready_s=float(seconds), mark=(lab_id, int(node)) + tuple(mark))
    except Exception:
        logging.exception("ready note failed for %s/%s", lab_id, node)
    return True


PROBE_S, PROBE_EVERY_S = 1800, 5     # how long a booting device's console is looked at for its prompt, and how often


def probe_unready(lab, lab_id, node, tenant, machine=None, sleep=time.sleep, clock=time.time):
    """A device whose type names no readiness line never reports ready, so the saved config "pushed after each boot"
    was never pushed and nothing said so (audit 12-13, A1-01: 16 of 30 types). For a node with that switch on, its
    console is looked at as the old boot watcher did: only once it has been silent for two looks, Enter, and a prompt
    there makes it ready (ready_seen, then the ready hooks once per boot). Ends when the device no longer runs in this
    lab or after PROBE_S. Off the caller's thread. -> the thread, or None when there is nothing to watch."""
    try:
        push = getattr(sys.modules.get("auto"), "push_wanted", None)     # loaded with the service's features
        if not push or not push(lab_id, node):
            return None
        import devtypes, enginetypes
        if machine is None:                               # the machine it was started on: its builder decides the line
            cl = _cluster()
            machine = cl.CTL.placement.member_of(lab_id, node) if cl and getattr(cl, "CTL", None) else None
        nd = unl.view(lab.tree)["nodes"].get(int(node)) or {}
        t = devtypes.type_of(enginetypes.STORE, nd)
        if devtypes.readiness_pattern(t, devtypes.builder_for(t, machine or clusterspec.MASTER)):
            return None                                   # the recorder says when it is ready
    except Exception:
        logging.exception("boot watch of %s/%s not started", lab_id, node)
        return None
    started = clock()

    def watch():
        quiet = 0
        while clock() - started < PROBE_S:
            sleep(PROBE_EVERY_S)
            try:
                if (lab_id, str(int(node))) not in core.running_pairs(tenant):
                    return
                if core.console_io(tenant, str(int(node)), wait=1.2, wake=False, lab_id=lab_id).strip():
                    quiet = 0
                    continue
                quiet += 1
                if quiet < 2 or clock() - started < 8:
                    continue
                text = core.console_io(tenant, str(int(node)), wait=1.5, lab_id=lab_id)
            except Exception:
                continue                                  # its console is not there yet, busy, or at a question: the next look
            tail = ([l for l in text.split("\n") if l.strip()][-1:] or [""])[0]
            if core.PROMPT.search(tail):
                ready_seen(lab_id, node, clock() - started, ("probe", int(started)), machine=machine,
                           late="its prompt was found by a look at its console")
                return
            quiet = 0
    th = threading.Thread(target=watch, daemon=True, name=f"boot-watch-{str(lab_id)[:8]}-{int(node)}")
    th.start()
    return th


def _ready_hooks(lab_id, node, mark):
    """The ready hooks (auto.ON_READY: the saved config pushed when the switch is on) for a device an agent runs, once per
    boot (second pass 12-08, P-5: they fired only from the old builder's boot watcher, and a device with a saved config
    booted blank). A boot already handed to them (its mark kept on disk) is not handed again after a restart of this
    service. Off the caller's thread."""
    auto = sys.modules.get("auto")
    hooks = list(getattr(auto, "ON_READY", []) or [])
    if not hooks:
        return
    try:
        tenant = core.tenant_of(lab_id, node)
        if tenant is None:
            return
        path, key = os.path.join(core.DATA, "ready_hooks.json"), f"{lab_id}:{int(node)}"
        with _ready_lock:
            try:
                with open(path) as f:
                    done = json.load(f)
            except (OSError, ValueError):
                done = {}
            if not isinstance(done, dict) or done.get(key) == list(mark):
                return
            done[key] = list(mark)
            tmp = path + ".part"
            with open(tmp, "w") as f:
                json.dump(done, f)
            os.replace(tmp, path)
    except Exception:
        logging.exception("ready hooks of %s/%s not run", lab_id, node)
        return

    def work():
        for fn in hooks:
            try:
                fn(tenant, node, lab_id)
            except Exception as e:
                logging.warning("on-ready hook failed for %s/%s: %s %s", lab_id, node, type(e).__name__, e)
    threading.Thread(target=work, daemon=True, name="ready-hooks").start()


_ready_lock = threading.Lock()


def ready_forget(alive):
    """Devices that no longer run: their next boot is announced again."""
    for k in [k for k in _ready_seen if k not in alive]:
        del _ready_seen[k]


def ready_look(call=None):
    """One look at this machine's recorder (the devices this machine's builders run). Never raises."""
    try:
        import conrecm
        r = (call or conrecm.conrecd.call)({"op": "list"}) or {}
        rows = r.get("devices") or []
        for d in rows:
            if isinstance(d.get("ready"), (int, float)) and not isinstance(d.get("ready"), bool) and d.get("tag") != "twinax-agent":
                ready_seen(d["lab"], d["node"], d["ready"], ("boot", d.get("boot")), late=d.get("ready_late"))
        return rows
    except Exception:
        return []


def watch_ready(every=1.0):
    def loop():
        while True:
            rows = ready_look()
            cl = _cluster()
            alive = {(d.get("lab"), int(d.get("node") or 0)) for d in rows}
            try:
                if cl:
                    alive |= {(e["lab"], int(e["node"])) for r in list(cl.CTL.reports.values()) for e in r.get("running") or []}
            except Exception:
                pass
            ready_forget(alive)
            time.sleep(every)
    threading.Thread(target=loop, daemon=True, name="ready").start()


def emit_state(lab, payload, by):
    """Emit a state event carrying, beside the old words, the node's state in the engine API's words (`now`: one of the six,
    with since and reason) and the state before (`prev`). The time-in-state store is updated here, at the moment it happens."""
    prev = None
    try:
        import enginestate, enginev1, iolicence
        lab_id, now = lab.tree.getroot().get("id"), time.time()
        if "node" in payload:
            got = enginestate.from_legacy(payload.get("state"), payload.get("action"))
            if got:
                name, died = got
                reason = enginestate.REASONS[died] if died else (payload.get("reason") if name in ("stopped", "unreachable") else None)
                if died == "crashed" and payload.get("reason") and (payload.get("oom") or payload["reason"].startswith(iolicence.NO_KEY)):
                    reason = payload["reason"]        # ended by the kernel for memory, or no IOL key: said as such, never "stopped on its own"
                failed = payload.get("state") == "failed"
                if failed and name == "stopped" and not reason:
                    reason = enginestate.DEFAULT_FAILED   # a failed start is never an ordinary stop (kept until the next verb)
                    payload = {**payload, "reason": reason}
                since, prev = enginev1.SINCE.update(lab_id, payload["node"], name, reason, now, announce=True,
                                                   # refused before it began (no "starting"): its own sentence
                                                   merge=(failed and not payload.get("unstarted")) or died == "crashed")
                payload = {**payload, "now": {"name": name, "since": since, **({"reason": reason} if reason else {})}}
        elif payload.get("nodes") and enginestate.from_legacy(payload.get("state")):
            name = enginestate.from_legacy(payload.get("state"))[0]
            with enginev1.SINCE.batch():
                was = {str(n): p for n in payload["nodes"] for p in [enginev1.SINCE.update(lab_id, n, name, None, now, announce=True)[1]] if p}
            prev = was or None                        # per node, for the nodes whose state this event changes
            payload = {**payload, "now": {"name": name, "since": now}}
    except Exception:
        pass                                          # the event itself always goes out
    return lab.emit(payload, by, prev) if prev is not None else lab.emit(payload, by)


def inflight(lab_id):
    """{node: "start"|"stop"|"wipe"|"reload"} for the verbs of this lab that have not finished."""
    with _inflight_lock:
        return dict(_inflight.get(lab_id) or {})


def _flight(lab_id, nodes, verb=None):
    """Mark nodes as having a verb in flight (verb given) or as done (verb None)."""
    with _inflight_lock:
        cur = _inflight.setdefault(lab_id, {})
        for n in nodes:
            if verb:
                cur[int(n)] = verb
            else:
                cur.pop(int(n), None)
        if not cur:
            _inflight.pop(lab_id, None)


def remote_gone(lab_id, node, reason="", oom=None):
    """A device on a cluster member stopped without twinax asking (its agent reports it failed): the same event a local
    crash gives, with the member's own sentence. Nothing is cleaned here: its machine's agent owns that device.
    `oom`: its agent found the kernel ended it for memory (wall | own | host): the sentence is the state's reason."""
    drop_claim(lab_id, node)                          # its start no longer counts for the quota (else refused for CLAIM_AFTER_S)
    _order_gone(lab_id, node)                         # first: even when its lab is no longer found, it holds no slot
    rel = core.lab_paths([lab_id]).get(lab_id)
    if not rel:
        return
    by = next((v[1] for k, v in _lab_by.items() if k[1] == lab_id), "")
    logging.getLogger("engine").info("node %s in lab %s stopped on its member without being asked: %s", node, lab_id[:8], reason or "no reason given")
    _seen(lab_id, node, False)                        # a crashed device is wanted stopped: nothing starts it again by itself
    extra = {"reason": reason} if reason else {}
    if oom and reason:
        extra["oom"] = oom
    emit_state(engine.get(core.LABS + rel), {"op": "state", "node": int(node), "state": "stopped", "action": "crashed", **extra}, by)


def _order_gone(lab_id, node):
    try:
        ORDER.gone(lab_id, int(node))
    except Exception:
        logging.exception("ordered start not told that %s/%s is gone", lab_id, node)


def _seen(lab_id, node, running):
    """A device was seen to stop without a verb (a member's agent reports a crash): what is wanted of it follows, at the
    moment it is seen, not at the next read of its lab (a reboot before that read replayed what the user had stopped). A
    verb in flight for it keeps its say. Never raises."""
    try:
        import enginev1
        enginev1.WANTED.observe(lab_id, int(node), running)
    except Exception:
        pass


def _want(lab_id, n, run, verb, by, tenant=None):
    """Record what a verb asks of a device (the engine's wanted state; `verb` stays pending until its result event).
    `tenant` = whose device it is (a replay after a reboot starts it as that user's).
    -> the intent, or None: recording it is never a reason for the verb itself to fail."""
    try:
        import enginev1
        return enginev1.WANTED.set(lab_id, n, run, verb, by, tenant=tenant)
    except Exception:
        return None


def verb_as(verb, lab_id, nodes, by, tenant):
    """A verb with nobody signed in (the supervisor: a replay after a reboot, verbs a restart of this service interrupted,
    starts that waited for a silent machine, the schedule): the same verb a user's request makes, as the user who last
    asked. A device on a member takes its launch options from the copy kept of its template. `service`: nobody signed in
    asked it now, so a start is judged device by device and by the pod owner's quota when `by` is no user (quota_name)."""
    rel = core.lab_paths([lab_id]).get(lab_id)
    if not rel:
        raise LookupError("that lab no longer exists")
    user = {"tenant": tenant, "username": by or "twinax", "lab": rel, "role": "admin", "service": True}
    return RUNTIME[verb](engine.get(core.LABS + rel), {"op": verb, "nodes": [int(n) for n in nodes]}, user, None)


def start_wanted(lab_id, nodes, by, tenant):
    return verb_as("start", lab_id, nodes, by, tenant)


def _running_anywhere(lab_id):
    cl = _cluster()
    return set(cl.CTL.running_remote(lab_id)) if cl else set()


def _exists(lab_id, node):
    rel = core.lab_paths([lab_id]).get(lab_id)
    return bool(rel) and int(node) in {int(n) for n in core.lab_nodes(rel)}


def _local(lab_id, node):
    if not _exists(lab_id, node):
        return False
    cl = _cluster()
    return not (cl and cl.member_of(lab_id, node))                # a member's own agent starts its devices again


def _supervisor():
    import enginev1, supervisor
    return supervisor.Supervisor(enginev1.WANTED, os.path.join(core.DATA, "engine"), _running_anywhere, _local, start_wanted,
                                 verb=verb_as, exists=_exists, busy=lambda lab_id: set(inflight(lab_id)))


def replay_after_reboot():
    """Once at service start (twinax.py): after a reboot of this server, what was wanted running is started again; after
    a restart of this service, the verbs it was carrying out when it stopped are carried out to the end."""
    import enginev1
    sup = _supervisor()
    # a lab the replay cannot read yet is published the moment it is marked: no read takes it as stopped meanwhile (M-45)
    sup.on_unjudged = lambda lid: (enginev1.UNJUDGED["labs"].add(lid), enginev1.UNJUDGED.update(until=time.time() + 60))
    try:
        return sup.start_up(enginev1.INTERRUPTED)
    finally:
        if getattr(sup, "unjudged", None):                      # labs whose state could not be read yet (a slow boot): asked
            enginev1.UNJUDGED.update(labs=set(sup.unjudged), until=time.time() + 60)   # again every 15 s for 10 min (M-45);
        enginev1.REPLAYED[0] = True                              # no read changes their "wanted" meanwhile; from now on a read
        if getattr(sup, "unjudged", None):                      # of every other lab makes "wanted" follow what is seen again
            def rest(tries=40):
                for _ in range(tries):
                    time.sleep(15)
                    enginev1.UNJUDGED["until"] = time.time() + 60          # held while the retries go on
                    try:
                        sup.replay_rest()
                    except Exception:
                        logging.exception("replay after the reboot")
                    enginev1.UNJUDGED["labs"] = set(sup.unjudged)
                    if not sup.unjudged:
                        return
                logging.warning("after the reboot, labs %s could never be read: their devices were not started again",
                                ", ".join(sorted(x[:8] for x in sup.unjudged)))
            threading.Thread(target=rest, daemon=True, name="replay-rest").start()


def waits_for_machine(lab_id, n):
    """A start whose machine does not answer stays asked (pending) instead of being dropped: it is carried out when the
    machine answers again (machine_back), or replaced by the next verb (a stop cancels it)."""
    logging.getLogger("engine").info("start of node %s in lab %s waits for its machine to answer again", n, lab_id[:8])


def machine_back(mid):
    """Cluster hook: member `mid` answers again after being silent. The starts that waited for it are carried out now."""
    cl = _cluster()
    if cl is None:
        return {}
    try:
        # every start still waiting is tried again, whatever machine it waits for: a start can wait on a machine other than
        # its placement (a fence to a silent holder), and one whose machine is still silent only waits again (item 5)
        return _supervisor().carry_out_waiting(lambda lab_id, node: True)
    except Exception:
        logging.exception("starts waiting for %s were not carried out", mid)
        return {}


def ends_stale(mid, labs):
    """Cluster hook: member `mid`'s devices have a tunnel end at an address that is its own or no machine's (LF-10): those
    labs' ports are worked out again from the placement, in place (no device restarts). `labs` = {lab id: one node}."""
    try:
        paths = core.lab_paths(set(labs))
    except Exception:
        logging.exception("the labs with stale tunnel ends on %s were not found", mid)
        return
    for lab_id, node in labs.items():
        try:
            rel, tenant = paths.get(lab_id), core.tenant_of(lab_id, node)
            if rel and tenant is not None:                  # never a guessed user: the ports' MACs come from it
                refresh_cluster(engine.get(core.LABS + rel), tenant)
            else:
                logging.warning("lab %s on %s has stale tunnel ends, not rewired: %s", lab_id, mid,
                                "its file is not found" if not rel else "its device's user is not known")
        except Exception:
            logging.exception("the stale tunnel ends of lab %s on %s were not refreshed", lab_id, mid)


def _want_batch():
    try:
        import enginev1
        return enginev1.WANTED.batch()
    except Exception:                             # as _want: never a reason for the verb itself to fail
        return contextlib.nullcontext()


def _want_done(lab_id, n, intent):
    if intent is None:
        return
    try:
        import enginev1
        enginev1.WANTED.done(lab_id, n, intent)
    except Exception:
        pass


_results = {}                 # (lab id, node) -> the last verb's result {action, ok, state, reason, at}: a move reads its own start's answer
RESULTS_MAX = 2000


def last_result(lab_id, node):
    return _results.get((lab_id, int(node)))


def start_failed(lab_id, node):
    """The sentence of a device whose last verb is a start that failed, else "" (final audit, Duet A-307)."""
    r = last_result(lab_id, node) or {}
    return "" if r.get("ok", True) or r.get("action") not in ("start", "reload") else r.get("reason") or "its start failed"


def _loader_watch(lab_id, n):
    """A device that started: a family that can stop at its boot loader has it watched (cfgrunner.Runner.started).
    The service loads cfgrunner at its start; a process without it (a tool, a test) has nothing to watch with."""
    runner = getattr(sys.modules.get("cfgrunner"), "RUNNER", None)
    if runner is None:
        return
    try:
        runner.started(lab_id, n)
    except Exception:
        logging.exception("boot loader watch of %s/%s not started", lab_id, n)


def _result(lab_id, n, action, ok, state="", reason=""):
    if len(_results) >= RESULTS_MAX:
        for k in sorted(_results, key=lambda k: _results[k]["at"])[:RESULTS_MAX // 4]:
            _results.pop(k, None)
    _results[(lab_id, int(n))] = {"action": action, "ok": bool(ok), "state": state or "", "reason": reason or "", "at": time.time()}


_stopping = {}                # (lab id, node) -> Event set when the stop or wipe of it has finished
STOP_HOLD_S = 120             # the longest a start waits for a stop of the same device before it goes on anyway
# Verbs on one device are carried out one after the other, in the order they were asked, and the last one asked wins: a
# verb whose turn comes after a later verb was asked is not carried out (start then stop 10 ms apart: the stop used to
# find nothing to stop yet, the start then finished, and the device ran with "stopped" wanted). One lock per device.
# The number and the wanted record of a verb are taken together, under one lock: else a start's record (written after its
# placement) could land after a later stop's and say the opposite of the last verb (review of 5a, item 6).
_order_lock, _node_locks, _seq = threading.RLock(), {}, {}


def _ask(lab_id, n):
    """A verb is asked of a device: -> its place in that device's order."""
    with _order_lock:
        k = (lab_id, int(n))
        _seq[k] = _seq.get(k, 0) + 1
        _node_locks.setdefault(k, threading.Lock())
        return _seq[k]


def _latest(lab_id, n, mine):
    """True while no verb was asked of the device after the one numbered `mine`."""
    with _order_lock:
        return _seq.get((lab_id, int(n))) == mine


def _turn(lab_id, n):
    with _order_lock:
        return _node_locks.setdefault((lab_id, int(n)), threading.Lock())


_claims, _claims_lock = {}, threading.Lock()     # (lab id, node) -> (tenant, its verb's number, until, its result is out)
_quota_lock = threading.Lock()                    # a start's judgement and its claims together: two starts are judged one by one
CLAIM_AFTER_S = 15            # a start that worked keeps its claim this long: what runs is read from reports that can lag
CLAIM_MAX_S = 1800            # never a claim for ever (a start whose answer never came)
_holds = {}                   # token -> {"keys": {(lab id, node)}, "tenant", "until"}: room kept for a reset's or a move's start
HOLD_MAX_S = 900              # never a hold for ever (a caller that died between its stop and its start)


def claimed(tenant):
    """{(lab id, node)} of this user's starts that were let through and have no result yet (in flight, or waiting their
    turn in the ordered start), and the devices a reset or a move holds room for between its stop and its start. The quota
    counts them as used (policy._asked; fixes3 review, item 8; fixes5 review, item 6)."""
    now = time.time()
    with _claims_lock:
        for k in [k for k, v in _claims.items() if v[2] < now]:
            _claims.pop(k, None)
        for t in [t for t, h in _holds.items() if h["until"] < now]:
            _holds.pop(t, None)
        return {k for k, v in _claims.items() if str(v[0]) == str(tenant)} | \
            {k for h in _holds.values() if str(h["tenant"]) == str(tenant) for k in h["keys"]}


def hold_room(lab_id, nodes, tenant):
    """Keep the quota's room for these devices from now (before a reset's or a move's stop) to its start: -> a token for
    release_room. Else another start took the room the stop freed, and the reset's or move's start (not judged again)
    put the user over the quota (fixes5 review, item 6)."""
    import uuid
    token = uuid.uuid4().hex
    with _claims_lock:
        _holds[token] = {"keys": {(lab_id, int(n)) for n in nodes}, "tenant": tenant, "until": time.time() + HOLD_MAX_S}
    return token


def release_room(token):
    with _claims_lock:
        _holds.pop(token, None)


def judge_and_hold(lab, nodes, user):
    """A reset's quota question, asked before its stop, and its room kept in the same step: -> (sentence, None) when
    refused, ("", token) when it fits."""
    bare = without_image(lab, nodes)              # they will not start: they take no room
    nodes = [n for n in nodes if n not in bare]
    with _quota_lock:
        why, _ = quota_refusal(lab, nodes, user)
        if why:
            return why, None
        return "", hold_room(lab.tree.getroot().get("id"), nodes, user["tenant"])


def drop_claim(lab_id, n, before=None):
    """The device stopped or died: the start claim it had goes (CLAIM_AFTER_S kept a finished start's claim 15 s, so the
    user's next start was refused with nothing running, fixes5 review, item 2). A stop takes only a claim of a start asked
    before it (`before`: the stop's number): a start asked during the stop's work is the device's next run and is never
    claimed again (fixes5 review 2, item 2). A death (`before` None) takes only a claim whose start has its result: one
    still being made is a new start. A reset's or move's hold stays."""
    with _claims_lock:
        v = _claims.get((lab_id, int(n)))
        if v and ((before is not None and v[1] < before) or (before is None and v[3])):
            _claims.pop((lab_id, int(n)), None)


def _claim(lab_id, n, tenant, seq):
    with _claims_lock:
        _claims[(lab_id, int(n))] = (tenant, seq, time.time() + CLAIM_MAX_S, False)


def _unclaim(lab_id, n, seq, keep_s=0):
    """The start numbered `seq` has its result: its claim goes (or stays `keep_s` more). A later start's claim is its own."""
    with _claims_lock:
        v = _claims.get((lab_id, int(n)))
        if v and v[1] == seq:
            if keep_s:                                    # its result is out: a death of the device may take it (drop_claim)
                _claims[(lab_id, int(n))] = (v[0], seq, time.time() + keep_s, True)
            else:
                _claims.pop((lab_id, int(n)), None)


def quota_name(user):
    """Whose rule judges a start: the asker's. A start nobody signed in made (`service`: the schedule, the supervisor's
    replays and resumes) asks as a name that may be no user at all ("schedule", "twinax", a record's `by`): then the rule of
    the pod's owner. Before (fixes3 review, item 4) no rule was found for those names and their starts were never judged."""
    name = user.get("username") or ""
    if not user.get("service"):
        return name
    try:
        pol = sys.modules.get("policy")
        if pol is not None and pol.rule(name):
            return name
        if re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", name) and core.sql(f"select username from users where username='{name}'"):
            return name                                   # a real user without a rule: no quota, as when that user asks
        return pod_owner(user["tenant"]) or name
    except Exception:
        logging.exception("whose quota judges a start as %s not found", name)
        return name


def _quota_want(lab, nodes, user):
    """The nodes a start adds: not up anywhere, and not already let through by a start still under way (counted there)."""
    lab_id = lab.tree.getroot().get("id")
    up = remote_running(lab)
    asked = {n for l, n in claimed(user["tenant"]) if l == lab_id}
    return [n for n in nodes if n not in up and n not in asked]


def quota_refusal(lab, nodes, user):
    """(sentence, the nodes it is about) when the quota an admin set for this user (policy.py: RAM, CPUs) leaves no room
    for these starts, else ("", []): the nodes already up are never named (fixes3 review, item 3). Asked in the engine's start, so it holds for every start path: twinax's builder, a member, the
    supervisor's replays, a group, the schedule, the reset. Never raises."""
    pol = sys.modules.get("policy")                   # loaded by the service with its features; absent = no quotas here
    if pol is None or not nodes:
        return "", []
    try:
        want = _quota_want(lab, nodes, user)
        if not want:
            return "", []
        ok, why = pol.start_allowed(quota_name(user), user["tenant"], need_lab(user), want)
        return ("", []) if ok else (why, want)
    except Exception:
        logging.exception("quota of %s not looked at", user.get("username"))
        return "", []


def quota_split(lab, nodes, user):
    """A start nobody waits on (`service`: a replay after a reboot, a resume, the schedule) is judged device by device:
    -> {node: sentence} for the ones that do not fit; the rest starts (fixes3 review, item 8). Never raises."""
    pol = sys.modules.get("policy")
    if pol is None or not nodes:
        return {}
    try:
        want = _quota_want(lab, nodes, user)
        if not want:
            return {}
        name = quota_name(user)
        if hasattr(pol, "start_split"):
            return dict(pol.start_split(name, user["tenant"], need_lab(user), want))
        ok, why = pol.start_allowed(name, user["tenant"], need_lab(user), want)
        return {} if ok else {n: why for n in want}
    except Exception:
        logging.exception("quota of %s not looked at", user.get("username"))
        return {}


_delayed = {}                  # (lab id, node) -> the timer of a start that waits for its node's boot delay
_firing = set()                # the same keys, from the end of the wait until its start has marked them (delayed())
_delayed_lock = threading.Lock()
_pending = {}                  # (lab id, node) -> {at, user, tenant, role}: the same waits, kept on disk (A1-05)


def _pending_path():
    return os.path.join(core.DATA, "engine", "boot-delays.json")


def _save_pending():
    """Under _delayed_lock. A wait the service is restarted in is waited out afterwards (resume_delayed): it was an
    in-memory timer only, and the device never started, with nothing said (audit 12-13, A1-05)."""
    try:
        path = _pending_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump([{"lab": k[0], "node": k[1], **v} for k, v in _pending.items()], f)
        os.replace(tmp, path)
    except OSError as e:
        logging.warning("boot delays not kept on disk (a restart now drops them): %s", e)


def _end_wait(lab_id, n, only=None):
    """Take a device's boot-delay wait from the table: the timer taken, or None (no wait, or another timer's when `only`
    names the one asking). One lock: a Stop at the instant the timer fired could pass between its check and its take,
    and the device started after the Stop (helper item 16)."""
    with _delayed_lock:
        t = _delayed.get((lab_id, int(n)))
        if t is None or (only is not None and t is not only):
            return None
        del _delayed[(lab_id, int(n))]
        if only is not None:
            _firing.add((lab_id, int(n)))
        if _pending.pop((lab_id, int(n)), None) is not None:
            _save_pending()
        return t


def delayed(lab_id):
    """The devices of a lab whose start was asked and waits for its boot delay: they count as starting, not as stopped
    (final audit, Duet A-302: `wait` said "ready" over a device that was off for five more minutes)."""
    with _delayed_lock:
        return {n for l, n in list(_delayed) + list(_firing) if l == lab_id}


def end_starts(lab_id, lab=None):
    """The lab goes (the Trash, a delete, an import in its place): every start of it that has not happened is off, the ones
    that wait for a boot delay and the ones in the ordered start's queue (final audit, Duet A-301: they ran for a lab
    nobody could open). What runs is the caller's to stop."""
    off = []
    for n in sorted(delayed(lab_id)):
        t = _end_wait(lab_id, n)
        if t is not None:
            t.cancel()
            off.append(n)
    for n, verb in sorted(inflight(lab_id).items()):
        if verb not in ("start", "reload"):
            continue
        with _order_lock:                                      # as a Stop asked after it: the start finds it is not the last verb
            _ask(lab_id, n)
            intent = _want(lab_id, n, False, "stop", "", None)
            _flight(lab_id, [n])
        _want_done(lab_id, n, intent)
        ORDER.gone(lab_id, n)
        off.append(n)
    if off and lab is not None:
        emit_state(lab, {"op": "state", "nodes": off, "state": "stopped", "action": "stop"}, "engine")
    return off


def _lab_now(lab, lab_id):
    """The lab a wait was begun for, as it is now: moved or renamed meanwhile, it is read at its new place. None when it is
    in the Trash or gone."""
    if not getattr(lab, "gone", False) and os.path.isfile(lab.path):
        return engine.get(lab.path)                            # not the one of then: a lab nobody looks at leaves memory, its edits
    import labs                                                # are in a newer one (Duet A-303: started with its old RAM)
    core._labids["at"] = 0                                     # the list of labs is older than the move
    rel = core.lab_paths([lab_id]).get(lab_id)
    return engine.get(core.LABS + rel) if rel and not labs.in_trash_path(rel) else None


def resume_delayed(timer=None):
    """At the service's start: each boot-delay wait the last run left is waited out (what is left of it) and its device
    started as the user who asked; its lab gone, it is said in the journal. -> [(lab id, node)] resumed."""
    try:
        with open(_pending_path()) as f:
            rows = json.load(f)
    except (OSError, ValueError):
        return []
    out = []
    for r in rows if isinstance(rows, list) else ():
        try:
            lab_id, n, at = str(r["lab"]), int(r["node"]), float(r["at"])
        except (KeyError, TypeError, ValueError):
            continue
        rel = core.lab_paths([lab_id]).get(lab_id)
        if not rel:
            logging.warning("node %s of lab %s waited for its boot delay when twinax lab restarted; its lab is gone", n, lab_id)
            continue
        user = {"tenant": int(r.get("tenant") or 0), "username": r.get("user") or "engine", "lab": rel,
                "role": r.get("role") or "user"}
        try:
            _boot_delays(engine.get(core.LABS + rel), lab_id, [n], user, None, None, timer=timer,
                         waits={n: max(1, int(at - time.time()))})
            out.append((lab_id, n))
        except Exception:
            logging.exception("the boot delay of node %s in lab %s was not resumed", n, lab_id)
    return out


def _boot_delays(lab, lab_id, nodes, user, cookie, done, timer=None, waits=None):
    """A node's boot delay (the lab file's `delay`, in seconds) is honoured when several devices are started together:
    the others start now, that one after its delay (a DHCP or TFTP server up before the device that needs it). It was
    stored and shown, and never read (audit 12-08, M13; owner's answer 3). A start of that one device alone starts it
    now; any later verb on it ends the wait. `waits`: {node: seconds} given (a wait resumed after a restart), else read
    from the lab file. -> the nodes that start now."""
    resumed, mine = waits is not None, {}
    if not resumed:
        waits = {}
        walk = getattr(lab.tree.getroot(), "iter", None)           # a lab with no node list (a stand-in) has no delays
        for el in walk("node") if walk else ():
            try:
                n, d = int(el.get("id")), int(float(el.get("delay") or 0))
            except (TypeError, ValueError):
                continue
            if n in nodes and d > 0:
                waits[n] = min(d, 3600)
        if len(waits) == len(nodes):                               # every one waits: the shortest wait is nobody's order
            first = min(waits.values())
            waits = {n: d - first for n, d in waits.items() if d > first}
    now = set()
    for n, d in waits.items():
        def fire(n=n):
            # this timer's own wait only: one that a later verb ended, or that a newer wait of the same number replaced
            # (the device was deleted and another took its number), never starts anything (Codex part 3, A15)
            if _end_wait(lab_id, n, mine.get(n)) is None:
                return
            try:
                now_ = _lab_now(lab, lab_id)
                if now_ is None:
                    logging.warning("node %s of lab %s is not started after its boot delay: its lab is in the Trash or gone", n, lab_id)
                    return
                who = user if now_ is lab else {**user, "lab": now_.path[len(core.LABS):]}
                RUNTIME["start"](now_, {"op": "start", "nodes": [n]}, who, cookie)
            except Exception as e:
                logging.exception("the delayed start of node %s in lab %s", n, lab_id)
                emit_state(lab, {"op": "state", "node": n, "state": "failed", "action": "start", "reason": f"not started: {e}", "unstarted": True}, "engine")
            finally:
                with _delayed_lock:
                    _firing.discard((lab_id, n))
        t = (timer or threading.Timer)(d, fire)                 # `timer`: a stand-in, in the tests
        t.daemon = True
        with _delayed_lock:
            _delayed[(lab_id, n)] = mine[n] = t
            _pending[(lab_id, n)] = {"at": time.time() + d, "user": user.get("username"), "tenant": user.get("tenant"),
                                     "role": user.get("role")}
            _save_pending()
        try:
            t.start()
        except Exception as e:                                 # no thread to wait in (a thread limit): it starts now with the
            with _delayed_lock:                                # others, nothing left waiting for ever (Codex r2 N-08)
                if _delayed.get((lab_id, n)) is t:
                    del _delayed[(lab_id, n)]
                    _pending.pop((lab_id, n), None)
                    _save_pending()
            if resumed:                                        # no other start carries it: it starts by itself now
                try:
                    RUNTIME["start"](lab, {"op": "start", "nodes": [n]}, user, cookie)
                except Exception:
                    logging.exception("the delayed start of node %s in lab %s", n, lab_id)
                continue
            now.add(n)
            logging.warning("node %s in lab %s starts without its %s s boot delay: %s", n, lab_id, d, e)
            continue
        with contextlib.suppress(Exception):
            lab.emit({"op": "boot_delay", "node": n, "seconds": d}, user.get("username") or "engine")
            emit_state(lab, {"op": "state", "node": n, "state": "starting", "action": "start"}, user.get("username") or "engine")
        if done:                                               # a caller that waits for every device (Reset lab, the API's
            done(n, True, "delayed")                           # start) has its answer now: taken, started after its delay.
                                                               # Without it the wait ran out and said "failed" (review P-42)
    return [n for n in nodes if n not in waits or n in now]


def power(action, done_state):
    def run(lab, op, user, cookie, _seqs=None, _done=None, _intents=None, _quota=True):
        """`_quota` False: a start of what ran a moment ago (a move's start after its stop, a reset's start, judged before
        its stop): the quota is not asked again (fixes3 review, item 8). Not an op key: a caller cannot set it."""
        import logging
        from concurrent.futures import ThreadPoolExecutor
        nodes = targets(lab, op)
        need_lab(user)                                         # refused here when the user has no lab open
        bk = sys.modules.get("backup")
        if action in ("start", "reload") and bk and bk.restoring():       # the labs are exchanged under it (final audit, Duet B-105)
            raise Fail(409, "A backup is being restored. Start devices once it is done.")
        tenant, by = user["tenant"], user["username"]
        lab_id = lab.tree.getroot().get("id")
        held = sys.modules.get("l6e_imagecommit")             # loaded with the service's features (lane L6e): a device whose
        if held and action in ("start", "reload", "wipe"):     # disk is being saved as an image or edited waits, with its sentence
            nodes = held.refuse_held(lab, lab_id, nodes, action, by)
        fresh = action == "start" and _seqs is None            # a start asked now (not a held one run again): it claims
        for n in nodes:                                        # any verb asked of a device ends its wait for a boot delay
            t = _end_wait(lab_id, n)
            if t is not None:
                t.cancel()
        if fresh and len(nodes) > 1 and not op.get("here"):
            nodes = _boot_delays(lab, lab_id, nodes, user, cookie, _done)
        if fresh:                                 # what can refuse it (the file the builder reads cannot be saved) comes before it takes
            lab.flush()                           # its place in the device's order: a Stop asked before it never sees a later
        # verb that is then refused, and passes over the device for it (12-05)
        bare = without_image(lab, nodes) if action == "start" else {}     # they stay off: they take no room of the quota or the plan
        fit, qskip = [n for n in nodes if n not in bare], {}
        with _quota_lock if fresh else contextlib.nullcontext():    # judged and claimed together: two starts one by one
            if fresh and _quota and user.get("service"):        # nobody waits on it: judged device by device, the rest starts
                qskip = quota_split(lab, fit, user)
                if qskip:
                    logging.getLogger("engine").warning("start of node(s) %s in lab %s refused for %s: %s", ",".join(str(n) for n in qskip),
                                                        lab_id[:8], by, "; ".join(sorted(set(qskip.values()))))
            elif fresh and _quota:
                why, refused = quota_refusal(lab, fit, user)
                if why:                           # refused before anything is marked: said in the journal, on the canvas, to the
                    logging.getLogger("engine").warning("start of node(s) %s in lab %s refused for %s: %s",     # caller (403), never started
                                                        ",".join(str(n) for n in refused), lab_id[:8], by, why)
                    for n in refused:             # only the ones it is about: a running device is never shown failed
                        _result(lab_id, n, action, False, "failed", f"not started: {why}")
                        emit_state(lab, {"op": "state", "node": n, "state": "failed", "action": action, "reason": f"not started: {why}", "unstarted": True}, by)
                    raise Fail(403, why)
            mine, intents = {}, {}
            with _want_batch():                   # the records of all of them in one write
                for n in nodes:                   # its place in the device's order, its wanted record and its in-flight mark: at once
                    if _seqs and n in _seqs:      # a held start keeps the place and the record it was asked with
                        mine[n], intents[n] = _seqs[n], (_intents or {}).get(n)
                        continue
                    with _order_lock:
                        mine[n] = _ask(lab_id, n)
                        intents[n] = _want(lab_id, n, action in ("start", "reload"), action, by, tenant)
                        _flight(lab_id, [n], action)
                    if fresh and n in fit and n not in qskip:      # counted as used by the quota until its result (claimed)
                        _claim(lab_id, n, tenant, mine[n])
        try:                                      # a start of them still waiting its turn in the ordered start is replaced now: it is
            if action in ("stop", "wipe"):        # let go at once and does nothing (last verb wins); one already let go holds no slot
                there_up = remote_running(lab)
            for n in nodes:
                if action != "start":
                    ORDER.gone(lab_id, n)
                if action in ("stop", "wipe") and n in there_up:
                    # it runs there now: its own RAM is what this stop frees, so its next start there is not judged again
                    ORDER.stopped_on(lab_id, n, queue_machine(lab_id, n))
            ORDER.poke()
        except Exception:
            logging.exception("ordered start not told of the %s", action)
        owned = list(nodes)                       # the nodes whose marks this call must clear if it fails before its worker runs
        held, later = {}, None
        try:
            if action == "start":                     # a stop of it is still in flight: it still shows as running, and the start
                held = {n: _stopping[(lab_id, n)] for n in nodes if (lab_id, n) in _stopping}    # was answered "already running"
                if held:                              # and lost (2026-11-24). Its start runs when that stop has finished.
                    def later():
                        for ev in held.values():
                            ev.wait(STOP_HOLD_S)
                        try:
                            run(lab, {**op, "all": False, "nodes": sorted(held)}, user, cookie, _seqs={n: mine[n] for n in held}, _done=_done,
                                _intents={n: intents[n] for n in held})
                        except Exception as e:        # its marks went in the re-run; the start the user was told went ahead says it failed
                            logging.getLogger("engine").exception("held start of node(s) %s in lab %s failed", ",".join(str(n) for n in held), lab_id[:8])
                            for n in held:
                                try:
                                    if _latest(lab_id, n, mine[n]):
                                        _result(lab_id, n, action, False, "failed", f"not started: {e}")
                                        emit_state(lab, {"op": "state", "node": n, "state": "failed", "action": action, "reason": f"not started: {e}"}, by)
                                    if _done:
                                        _done(n, False, "failed")
                                except Exception:
                                    logging.exception("held start's failure not shown")
                    nodes = [n for n in nodes if n not in held]
                    owned[:] = nodes                  # the held ones are their re-run's to settle
            if action in ("stop", "wipe"):
                for n in nodes:
                    _stopping.setdefault((lab_id, n), threading.Event())
            if nodes:                                 # every verb has its line: who asked, for which devices. A start's line is also where
                # its time is counted from in the journals: this, "resolve", "start ... asked of", the agent's "launched in"
                logging.getLogger("engine").info("%s of node(s) %s in lab %s asked by %s", action, ",".join(str(n) for n in nodes), lab_id[:8], by)
            # what fits starts; the rest says why. `here`: started where it is, nothing placed (a snapshot put back on this server's disk)
            bare = {n: why for n, why in bare.items() if n in nodes}        # one held behind its stop is its re-run's to say
            planned, skipped = (admit(lab, [n for n in nodes if n not in qskip and n not in bare], tenant, still=lambda n: _latest(lab_id, n, mine[n]))
                                if action == "start" and not op.get("here") else ({}, {}))
            skipped = {**skipped, **bare}
            # already running: nothing to do. Starting it again waited for it to "stop" and then started a second time,
            # which could undo a stop sent meanwhile (Start all on a half-running lab, then Stop all).
            already = remote_running(lab, wanted_only=True) & set(nodes) if action == "start" else set()
            total, nodes = len(nodes), [n for n in nodes if n not in skipped and n not in already and n not in qskip]
            try:
                if not fresh:                         # a fresh start's flush came before its place (above)
                    lab.flush()
            except OSError as e:                      # a Stop or Wipe goes on (Wipe is what frees a full disk; a device only in
                if action not in ("stop", "wipe"):    # memory cannot be running); a Start needs the file the builder reads (round 2, item 4)
                    raise
                logging.getLogger("engine").error("%s of lab %s goes on unsaved: %s", action, lab_id[:8], e)
            first = emit_state(lab, {"op": "state", "nodes": nodes, "state": {"start": "starting", "stop": "stopping", "wipe": "wiping", "reload": "reloading"}[action], "total": total}, by)
            if planned:
                announce_placement(lab, planned, by)
            lock, done = threading.Lock(), 0
            def settle(n, wait=False):
                """A verb that ends without its turn of work (already true, not started): its marks go, if it is still the last."""
                _unclaim(lab_id, n, mine[n])
                if _latest(lab_id, n, mine[n]):
                    _flight(lab_id, [n])
                    if wait:
                        waits_for_machine(lab_id, n)
                    else:
                        _want_done(lab_id, n, intents.get(n))

            def not_started(n, why):
                """Not started: it does not fit (or cannot run there). Said in one sentence; the rest still starts and what is
                wanted of it stays as asked, for the user to place (spec section 8: nothing is refused)."""
                nonlocal done
                logging.warning("start of node %s in lab %s: not started (%s)", n, lab_id[:8], why)
                _result(lab_id, n, action, False, "failed", f"not started: {why}")
                with lock:
                    done += 1
                    emit_state(lab, {"op": "state", "node": n, "state": "failed", "action": action, "reason": f"not started: {why}",
                                     "done": done, "total": total, "unstarted": True}, by)
                settle(n)
                if _done:
                    _done(n, False, "failed")

            waiting = {}
            cl_ = _cluster()
            for n in [n for n in skipped if n not in bare]:      # pinned to (or still held by) a machine that does not answer: that is a start that
                try:                                  # waits for it, as one asked of that machine directly (review of 5a, item 5)
                    mid = cl_.CTL.waits_for(lab_id, n) if cl_ else None
                except Exception:
                    mid = None
                if mid:
                    waiting[n] = skipped.pop(n)
            for n in sorted(already):
                done += 1
                emit_state(lab, {"op": "state", "node": n, "state": "running", "action": action, "done": done, "total": total}, by)
                settle(n)
                if _done:
                    _done(n, True, "running")
            for n, why in skipped.items():            # not started: no room for it (or it cannot run there); the user decides
                not_started(n, why)
            for n, why in qskip.items():              # over the user's quota: its own reason, as any other "not started"
                not_started(n, why)
            for n, why in waiting.items():
                done += 1
                logging.warning("start of node %s in lab %s: waits (%s)", n, lab_id[:8], why)
                _result(lab_id, n, action, False, "unavailable", why)
                emit_state(lab, {"op": "state", "node": n, "state": "unavailable", "action": action, "reason": why, "done": done, "total": total}, by)
                settle(n, wait=True)
                if _done:
                    _done(n, False, "unavailable")
            nodes = [n for n in nodes if n not in waiting]

            def one(n):
                with _turn(lab_id, n):                    # after any verb asked of this device before this one
                    if not _latest(lab_id, n, mine[n]):   # a later verb was asked meanwhile: it is the one that counts
                        try:
                            shown = "running" if n in remote_running(lab) else "stopped"
                        except Exception:                 # it still finishes: a start held behind this stop waited 120 s
                            logging.exception("%s of node %s in lab %s: what runs could not be read", action, n, lab_id[:8])
                            shown = None                  # the later verb's own result says what it is
                        return finish(n, True, shown=shown, superseded=True)
                    return work_on(n)

            def work_on(n):
                cl = _cluster()
                if action in ("start", "reload") and not 0 < int(n) <= MAX_NODE_ID:     # a hand-edited lab file: said, not started
                    return finish(n, False, "failed", f"device number {n} is past the {MAX_NODE_ID} a lab holds: "
                                                      "give it a number from 1 to 255 in the lab's file")
                try:
                    member = cl.member_of(lab_id, n) if cl else None
                    if cl and not member and action in ("start", "reload"):
                        # the master is just a node: its own agent builds the device, as on every other machine
                        member = master_runtime(lab, lab_id, n, tenant, cl)
                        if member:
                            announce_placement(lab, {n: member}, by)
                        else:                         # its disk is with this server's agent, which cannot take it now: it is
                            why = agent_kept(lab, lab_id, n, tenant, cl)      # never started blank elsewhere
                            if why:
                                return finish(n, False, "failed", why)
                    if action in ("start", "reload"):
                        resolve_note(lab, lab_id, n, tenant, member)
                    if cl and action == "wipe":               # a wiped disk must never come back from an old synced copy
                        cl.CTL.sync.forget(lab_id, n)
                    if member:                                # placed on a satellite: its agent runs it, not this server
                        if action == "start":                 # a copy another machine still holds (the planner chose a new one) stops first
                            fence = cl.CTL.fence(lab_id, n, keep=member)
                            if not fence["ok"]:
                                return finish(n, False, fence["state"], fence["reason"])
                        # a later verb ends this one's wait on the member at once, and keeps a start that is not yet on the member's
                        # list from ever being put there (a stop asked 50 ms into a start waited out the whole start before)
                        # a wipe reaches every machine that keeps a disk of it, not only the one it is placed on (audit
                        # 12-08, M7: an older disk left on the machine it ran on before booted again after a move back)
                        kept_by = set(cl.CTL.desired.keepers(lab_id, n)) | {member} if action == "wipe" else ()
                        res = cl.CTL.request(member, lab_id, n, action, lambda: _remote_spec(lab, lab_id, n, tenant, cookie, cl),
                                             cancelled=lambda: not _latest(lab_id, n, mine[n]))
                        if action == "wipe":
                            # no other machine on record (a disk left before records were kept): every machine is asked
                            # once; and the others are asked also when the machine it is placed on did not answer or
                            # confirm, or its older disk elsewhere booted again later (second pass 12-08, P-1)
                            scope = set(kept_by) if set(kept_by) - {member} else {m.id for m in cl.CTL.store.all()} | {member}
                            if res["ok"]:
                                left = cl.CTL.wipe_everywhere(lab_id, n, only=scope)     # each one's own word that its disk is gone
                                if left:
                                    return finish(n, False, "failed", left)
                            else:
                                with contextlib.suppress(Exception):
                                    cl.CTL.wipe_everywhere(lab_id, n, only=scope - {member})
                        if not res["ok"] and not _latest(lab_id, n, mine[n]):     # a later verb (a stop) ended it: that one counts
                            up = n in remote_running(lab)
                            return finish(n, True, shown="running" if up else "stopped", superseded=True)
                        if action == "start":
                            _learn_refusal(cl, lab, n, member, res)
                        if res["ok"] and action in ("stop", "wipe") and str(n) not in cl.CTL.placement.pins(lab_id):
                            cl.CTL.placement.drop_auto(lab_id, [n])      # stopped: the next start is scored again
                            announce_placement(lab, {n: None}, by)
                        if res.get("kept"):               # a reload refused before its stop: it still runs, and every reader
                            return finish(n, False, res["state"], res["reason"], shown="running", kept=True)   # says so (item 2)
                        return finish(n, res["ok"], res["state"], res["reason"])
                    if action in ("start", "reload"):         # no machine takes it: said, never a call of a builder that is not there
                        return finish(n, False, "failed", no_builder(lab, n, cl))
                    if cl and action == "wipe":               # a stopped device is placed nowhere: whichever agent kept its disk
                        only = None
                        if op.get("here"):                    # a save point's or snapshot's wipe: this server's own files, which
                            import placement                  # are what its record is of; what another machine kept is not its
                            h = placement.host_agent(cl.CTL.store.all())      # to delete (second pass 12-08, P-6)
                            only = {h["id"]} if h else set()
                        left = cl.CTL.wipe_everywhere(lab_id, n, only=only)      # (this server's own first) deletes it, and says so
                        if left:
                            return finish(n, False, "failed", left)
                    okd = True                                # a stop or a wipe with no member holding it: nothing of it runs
                except Exception:
                    logging.exception("Power %s failed for node %s", action, n)
                    okd = False
                finish(n, okd)

            def finish(n, okd, why_state=None, reason="", shown=None, superseded=False, kept=False):
                """The node's result event. A satellite that cannot answer gives `unavailable` (and a reason), not a hang.
                `superseded`: a later verb took this one's place before its turn; the event says what the device is now.
                `kept`: the verb was refused before it touched the device, which runs on as it was (`shown`)."""
                nonlocal done
                extra = {"reason": reason} if reason else {}
                if kept:
                    extra["kept"] = True
                if superseded:
                    extra["superseded"] = True
                if not okd:                               # a verb that did not do what was asked always leaves a line (none before: a start
                    logging.warning("%s of node %s in lab %s: %s%s", action, n, lab_id[:8], why_state or "failed", f" ({reason})" if reason else "")   # on an agent came to nothing unseen, 2026-11-24)
                latest = _latest(lab_id, n, mine[n])
                if action == "start":                     # its result is out: no longer counted as asked (kept a moment when it runs)
                    _unclaim(lab_id, n, mine[n], CLAIM_AFTER_S if okd and not superseded else 0)
                elif action in ("stop", "wipe") and okd and not superseded:
                    drop_claim(lab_id, n, mine[n])        # stopped: the start before it is not counted any more
                outcome[n] = bool(okd) and not superseded     # the ordered start: its process runs now (or it holds no slot)
                if not superseded:
                    _result(lab_id, n, action, okd, why_state, reason)
                if okd and not superseded and action in ("start", "reload"):
                    _loader_watch(lab_id, n)
                if latest:                                # a later verb's own mark stays until that verb has finished
                    _flight(lab_id, [n])
                if action == "start" and why_state == "unavailable" and latest:
                    waits_for_machine(lab_id, n)          # still wanted: carried out when its machine answers again (or replaced by a stop)
                else:
                    _want_done(lab_id, n, intents.get(n))
                if action == "wipe" and okd and not superseded:
                    try:
                        import snapshots
                        snapshots.wiped(tenant, lab_id, n)
                    except Exception:
                        logging.exception("snapshot records of node %s after its wipe", n)
                if action in ("stop", "wipe"):
                    ev = _stopping.pop((lab_id, n), None)
                    if ev:
                        ev.set()
                with lock:
                    done += 1
                    emit_state(lab, {"op": "state", "node": n, "state": shown or (done_state if okd else "unavailable" if why_state == "unavailable" else "failed"),
                                     "action": action, "done": done, "total": total, **extra}, by)
                if _done:
                    try:
                        _done(n, okd and not superseded, shown or (done_state if okd else why_state or "failed"))
                    except Exception:
                        logging.exception("verb result listener")
                if action in ("start", "reload") and okd and not superseded and not kept:
                    probe_unready(lab, lab_id, n, tenant)     # a type that never says "ready": its prompt is looked for (A1-01)

            outcome = {}

            def ordered():
                """A start through the ordered start (one queue per machine, shared by every lab). -> False when it is
                switched off or this start cannot be ordered (then the start before it runs: never a start lost). A device
                waiting its turn keeps its in-flight mark (not `settled`); a later verb lets it go at once, and its start then
                finds it is not the last verb (the same last-verb-wins and `cancelled` path as any start)."""
                if action != "start" or not nodes or _order_conf().get("enabled") is False:
                    return False
                def launch(n):
                    one(n)
                    wire_soon(lab, tenant, cookie)    # its cables and tunnels now, not when the whole queue has gone (review 1)
                    return outcome.get(n, False)
                try:
                    items = order_items(lab, lab_id, nodes, launch, lambda n: _latest(lab_id, n, mine[n]), not_started, tenant=tenant)
                except Exception:
                    logging.warning("start of lab %s: not ordered (four at a time instead)", lab_id[:8], exc_info=True)
                    return False
                try:
                    ORDER.run(items, serial_pairs(lab), first=bool(op.get("first")))
                except Exception:                     # never a start lost: what the queue did not take is started as before
                    logging.exception("start of lab %s: the ordered start failed; the rest starts four at a time", lab_id[:8])
                    rest = [it.node for it in ORDER.withdraw(items)]
                    with ThreadPoolExecutor(max_workers=POWER_PARALLEL) as pool:
                        list(pool.map(one, rest))
                return True

            def work():
                if not ordered():
                    # stops are not paced: a lab's stop takes as long as its slowest device, not the sum
                    width = POWER_PARALLEL if action in ("start", "reload") else min(STOP_PARALLEL, max(1, len(nodes)))
                    with ThreadPoolExecutor(max_workers=width) as pool:
                        list(pool.map(one, nodes))
                refresh_cluster(lab, tenant, cookie)  # a device started or stopped: tunnels and remote ports of its networks change
            threading.Thread(target=work, daemon=True).start()
            if later:                                 # only once this start is answered "accepted": a refused one (a full disk at
                threading.Thread(target=later, daemon=True).start()     # the flush) never runs after the stop (12-05)
                later = None
        except BaseException:
            # anything that raises between the marks and the worker (placement, a full disk at the flush, the event) would
            # leave them for ever: never settled, ignored by what is seen, carried out again at the next restart (review 2, item 5)
            for n in owned + (sorted(held) if later else []):     # a held start not let go yet is refused with the rest
                _unclaim(lab_id, n, mine[n])
                if _latest(lab_id, n, mine[n]):
                    _flight(lab_id, [n])
                    _want_done(lab_id, n, intents.get(n))
                    if not (_seqs and n in _seqs):    # refused: its place goes back, so the verb before it (a stop) is still
                        with _order_lock:             # the last one asked and is carried out, not passed over for it
                            if _seq.get((lab_id, int(n))) == mine[n]:
                                _seq[(lab_id, int(n))] = mine[n] - 1
                ev = _stopping.pop((lab_id, n), None) if action in ("stop", "wipe") else None
                if ev:                                # whatever the order: a start held behind this stop must not wait 120 s
                    ev.set()                          # (review 3, item 6); the device's turn lock still orders the work
            raise
        return first
    return run


def verb_and_wait(lab, verb, nodes, user, cookie=None, timeout=STOP_HOLD_S, here=False, quota=True):
    """A verb for a caller that must go on only once it is done (a snapshot put back, a lab sent to the Trash): the same
    verb every other caller makes (wanted state, order, events), then a wait for each node's result. `quota` False: a
    start the caller judged already (the reset, before its stop).
    -> {node: (ok, state)} for the nodes that finished within `timeout`."""
    want, got, ev, lk = {int(n) for n in nodes}, {}, threading.Event(), threading.Lock()
    if not want:
        return {}

    def done(n, ok, state):
        with lk:
            got[int(n)] = (bool(ok), state)
            if want <= set(got):
                ev.set()
    RUNTIME[verb](lab, {"op": verb, "nodes": sorted(want), **({"here": True} if here else {})}, user, cookie, _done=done,
                  **({} if quota else {"_quota": False}))
    ev.wait(timeout)
    with lk:
        return dict(got)


def freeze_node(lab, n, on, user):
    """The freeze verb (engine spec, section 6): a running device's processes stop where they are, its RAM kept, on any
    builder and any machine, or run on. Its own event either way, with the sentence when it could not be done.
    -> "" when done (or asked of its machine's agent), else why not."""
    lab_id, n = lab.tree.getroot().get("id"), int(n)
    cl = _cluster()
    member = cl.member_of(lab_id, n) if cl else None
    if cl and not member and getattr(cl.CTL, "_own_agent_id", None):
        member = cl.CTL._own_agent_id() or None          # "the master": its devices run under this server's own agent (Codex r2 N-07)
    why = "" if member and cl.CTL.set_frozen(member, lab_id, n, on) else "it does not run"
    logging.getLogger("engine").info("%s of node %s in lab %s asked by %s%s", "freeze" if on else "unfreeze", n, lab_id[:8],
                                     user.get("username"), f": not done, {why}" if why else "")
    lab.emit({"op": "frozen", "node": n, "frozen": bool(on) if not why else not on, **({"reason": why} if why else {})}, user.get("username"))
    return why


# ---------------------------------------------------------------- ordered start (engine step 5c, spec section 8)
# A lab's start goes through one queue per machine (order.Starts): the slowest to get ready first, at the pace that
# machine can take, RAM as a hard line. Switched off by data, without a deploy: data/engine/order.json {"enabled": false}
# = the start before it (four at a time, all at once). The same file holds the measured pace per machine.
import order
_psi_last = {}                # machine -> (time, running total of CPU stall in us): pressure over the last look


def _order_conf():
    try:
        with open(os.path.join(core.DATA, "engine", "order.json")) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _psi_now(machine, at, total):
    """CPU pressure (%) between this reading of the kernel's running total and the one before (None at the first, or
    when the one before is too old to say anything about now). A reading less than PSI_MIN_S after the last kept one
    gives that one's value again: a window of a few milliseconds reads 0, which would look calm."""
    if total is None or at is None:
        return None
    was = _psi_last.get(machine)
    if was and 0 <= at - was[0] < PSI_MIN_S:
        return was[2]
    now = None
    if was and 0 < at - was[0] <= 10:
        now = round(min(100.0, max(0.0, (int(total) - was[1]) / ((at - was[0]) * 1e6) * 100)), 2)
    _psi_last[machine] = (at, int(total), now)
    return now


PSI_MIN_S = 0.5


def _agent_caps():
    try:
        import caps                                   # agent/ is on the path already (conrecm puts it there)
    except ImportError:
        sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
        import caps
    return caps


def machine_facts(machine):
    """What the ordered start needs of one machine, from what it reports: this server reads its own; a member's comes
    with its heartbeat (every 2 s). The master is a machine like the others. `usable`: False for a member that does not
    answer (its waiting starts then go to the path that waits for it). `worst_s`: the slowest time to ready measured on
    the cluster, for a holder whose own type was never measured."""
    import autoplace
    cl = _cluster()
    if machine == clusterspec.MASTER:
        caps = _agent_caps()
        mem = caps.meminfo() or {}
        f = {"name": socket.gethostname(), "free_mb": mem.get("MemAvailable"), "total_mb": mem.get("MemTotal"), "cpus": os.cpu_count(),
             "load1": os.getloadavg()[0], "psi_cpu": caps.pressure("cpu"), "usable": True}
        f["psi_cpu_now"] = _psi_now(machine, time.monotonic(), caps.pressure_total("cpu"))
        mcaps = (getattr(cl.CTL, "_caps", None) or {}) if cl else {}
        f["wall"] = caps._safe(caps._wall)
    else:
        m = cl.CTL.store.get(machine) if cl else None
        if m is None:
            return {"usable": False}
        r, mcaps = m.res or {}, m.caps or {}
        f = {"name": m.name, "free_mb": r.get("ram_free_mb"), "total_mb": mcaps.get("ram_mb"), "cpus": r.get("cpus") or mcaps.get("cpus"),
             "load1": r.get("load1"), "psi_cpu": r.get("psi_cpu"), "psi_cpu_now": _psi_now(machine, m.last_seen, r.get("psi_cpu_us")),
             "usable": not cl.CTL._unusable(m, True), "wall": r.get("wall") if isinstance(r.get("wall"), dict) else None}    # live only
    f["reserve_mb"] = autoplace.reserve_mb({"total_mb": f.get("total_mb"), "caps": mcaps})
    if isinstance(mcaps.get("reserve_cpus"), int):
        f["reserve_cpus"] = mcaps["reserve_cpus"]
    f["worst_s"] = _measures().worst()
    return f


QUICK_S = 1.0                 # a type whose worst measured time to ready is under this holds no slot (containers, VPCS)
_info = {}                    # lab id -> (lab version, {node: what the ordered start needs of it})


def _node_info(lab_id, node, machine):
    """{nominal_mb, units, worst_s, quick} of a device, from its lab file and the measurements (cached per lab version)."""
    import autoplace, devtypes, enginetypes
    rel = core.lab_paths([lab_id]).get(lab_id)
    if not rel:
        return {}
    lab = engine.get(core.LABS + rel)
    have = _info.get(lab_id)
    if not have or have[0] != lab.version:
        have = _info[lab_id] = (lab.version, {})
    key = (int(node), machine)
    if key not in have[1]:
        nd = unl.view(lab.tree)["nodes"].get(int(node)) or {}
        t = devtypes.type_of(enginetypes.STORE, nd)
        got = _measures().get(t["id"], str(nd.get("image") or ""), machine) or {}
        try:
            units = max(1, int(float(nd.get("cpu") or 1)))
        except (TypeError, ValueError):
            units = 1
        have[1][key] = {"nominal_mb": autoplace.need_mb({"ram": nd.get("ram"), "type": nd.get("type")}), "units": units,
                        "worst_s": got.get("worst_s"), "quick": got.get("worst_s") is not None and got["worst_s"] < QUICK_S}
    return have[1][key]


def machine_usage(machine):
    """The running set of one machine: {(lab, node): {cpu_s, mem_mb, nominal_mb, ready, pattern, quick, worst_s, units}},
    from its agent's report (the master's: this server's own agent). `pattern` is what the recorder holds for the
    device, never the type file's word: a device the recorder does not hold can never say it is ready."""
    import placement
    cl, out = _cluster(), {}
    mids = [machine]
    if machine == clusterspec.MASTER:
        host = placement.host_agent(cl.CTL.store.all()) if cl else None
        mids = [host["id"]] if host else []
    for mid in mids:
        for e in ((cl.CTL.reports.get(mid) or {}).get("running") or []) if cl else []:
            if e.get("state") in ("starting", "running"):
                out[(e["lab"], int(e["node"]))] = {"cpu_s": e.get("cpu_s"), "mem_mb": e.get("mem_mb"), "ready": e.get("ready") is not None,
                                                   "pattern": bool(e.get("ready_pattern"))}
    for k, e in out.items():
        try:
            e.update(_node_info(k[0], k[1], machine))
        except Exception:
            e.setdefault("nominal_mb", 0)
    return out


ORDER = order.Starts(machine_facts, machine_usage, lambda: _order_conf())


_wiring, _wiring_lock = {}, threading.Lock()      # lab path -> True while a wiring pass is asked for (one worker per lab)


def wire_soon(lab, tenant, cookie=None):
    """A device of an ordered start is up: one pass of the lab's wiring (refresh_cluster: the agents' ports and the
    tunnels between machines) soon, coalesced: asks made while a pass runs make one more pass, never one each. The
    start's own final pass still runs when its queue has gone. Never raises."""
    key = getattr(lab, "path", None) or id(lab)
    with _wiring_lock:
        if key in _wiring:
            _wiring[key] = True                   # one more pass when the running one ends
            return
        _wiring[key] = False

    def worker():
        while True:
            try:
                refresh_cluster(lab, tenant, cookie)
            except Exception:
                logging.exception("wiring pass of lab %s failed", key)
            with _wiring_lock:
                if not _wiring.get(key):
                    _wiring.pop(key, None)
                    return
                _wiring[key] = False
    try:
        threading.Thread(target=worker, daemon=True, name="wiring").start()
    except Exception:                             # no thread: its mark must not stay, or no pass of this lab would run again
        with _wiring_lock:                        # (fixes5 review 2, item 4)
            _wiring.pop(key, None)
        logging.exception("wiring pass of lab %s not started", key)


def serial_pairs(lab):
    """[(a, b)] devices joined by a serial link (the lab keeps those on the interface itself: remote_id), whatever their type."""
    out = set()
    try:
        for n in lab.tree.getroot().iter("node"):
            for i in n.findall("interface"):
                if i.get("type") == "serial" and str(i.get("remote_id") or "").isdigit() and int(i.get("remote_id")):
                    a, b = int(n.get("id")), int(i.get("remote_id"))
                    out.add((min(a, b), max(a, b)))
    except (TypeError, ValueError, AttributeError):
        pass
    return sorted(out)


def dyn_view(lab, view):
    """The lab view with every Dynamips router's slots on its node (`slots`: {slot: module}; an empty slot is left out).
    The lab file keeps them as elements of the node, which the view leaves out; clusterspec.dyn_slots reads them, and
    refuses a view that was not through here. Never raises: a router whose slots cannot be read gets none, and its start
    then says so."""
    try:
        for n in lab.tree.getroot().iter("node"):
            if n.get("type") != "dynamips" or not str(n.get("id") or "").isdigit():
                continue
            node = (view.get("nodes") or {}).get(int(n.get("id")))
            if node is not None:
                import decc_routes      # the one reading rule: both spellings, merged bay by bay (M195)
                node["slots"] = decc_routes.current(n)
    except (TypeError, ValueError, AttributeError, KeyError):
        logging.exception("the slots of this lab's Dynamips routers were not read")
    return view


def serial_check(spec, mid, cl):
    """A device with serial links goes only to an agent that carries them (its caps say `iol_serial`): an older agent would
    start it with those links dead, in silence. -> None, or SpecError with the sentence."""
    try:
        m = next((p for p in cl.CTL.pool_members() if p["id"] == mid), None)
    except Exception:
        m = None
    if not ((m or {}).get("caps") or {}).get("iol_serial"):
        raise clusterspec.SpecError(f"{spec.get('name') or 'this device'} has a serial link and the agent on {(m or {}).get('name') or mid} "
                                    f"cannot carry it: update that machine's agent, or place the device on another machine")


def _qemu_need(node, cookie=None):
    """What a QEMU device asks of its machine's agent beyond its type, for the plan (autoplace.lacks): the processor type
    whose UEFI firmware it boots with, and a lone Nokia node's card line (full review 12-06, C4/C5). {} for any other."""
    if node.get("type") != "qemu" or not node.get("template"):
        return {}
    try:
        import l6d_multivm, mover
        tpl = run_options(node["template"], cookie) or {}
        q = {"arch": clusterspec._opt(node, tpl, "qemu_arch", "x86_64"), "options": clusterspec._opt(node, tpl, "qemu_options")}
        need = mover.uefi_need(q) or {}
        try:                                      # its disks' controllers, from the image's files as the spec reads them (A2-09)
            bus = mover.disk_bus({"disks": clusterspec.disks("qemu", node.get("image") or "", _image_files, q["options"] or "")})
        except (OSError, clusterspec.SpecError):
            bus = []
        return {"uefi": need.get("arch"), "uefi_secure": bool(need.get("secure")), "disk_bus": bus,
                "smbios": bool(l6d_multivm.nokia_type(node, tpl)) and not _bundle(node)}
    except Exception:
        logging.exception("plan needs of node %s not read", node.get("id"))
        return {}


def plan_dev(lab, lab_id, view, n, table=None, serial=None):
    """What the start's own checks ask of a machine for device n (autoplace.lacks), as the plan reads it: the plan never
    picks a machine that would refuse it, and a pin is refused with the same sentence (full review 12-06, C8). `table`
    and `serial` (the lab's outside table, the nodes with a serial link) are read here when not given."""
    import outside
    table = outside_table(lab_id) if table is None else table
    serial = {x for pair in serial_pairs(lab) for x in pair} if serial is None else serial
    nd = view["nodes"][n]
    return {"node": n, "name": nd.get("name"), "type": nd.get("type"), "ram": nd.get("ram"), "image": nd.get("image"),
            "outside": outside.tags_of_node(view, n, table), "local": outside.local_peers(view, n, table),
            "ovs": l6f_ovs.node_on_ovs(view, n), "multivm": _bundle(nd),
            "ctr_init": _ctr_init(nd), "console": nd.get("console"), "serial": n in serial and nd.get("type") == "iol", "day0": _day0_need(lab, lab_id, view, n),
            **_qemu_need(nd, cookie=getattr(lab, "cookie", None))}


def _ctr_init(node):
    """Does the device's type run its own init in a container (`container.init`, cEOS)? Only an agent that says
    `ctr_init` gives it what that needs; an older one would start it and its init would fail inside, unsaid."""
    if node.get("type") != "docker":
        return False
    try:
        import devtypes, enginetypes
        return (devtypes.type_of(enginetypes.STORE, node).get("container") or {}).get("init") is True
    except Exception:
        return False


def _day0_need(lab, lab_id, view, n):
    """The day-0 files a device's start will need (day0_delivery, read only), for the plan; None when none or when they
    cannot be read now: the start's own check then says it."""
    try:
        return day0_delivery(lab, lab_id, view, n)
    except clusterspec.SpecError:
        return None


def _bundle(node):
    """Is this device made of several VMs (a bundle template: vMX, vQFX, distributed SR OS)? Only an agent whose caps say
    `multivm` is planned for it (second review 12-06, item 1)."""
    try:
        import l6d_multivm
        return l6d_multivm.is_bundle(node.get("template"))
    except Exception:
        return False


def agent_check(spec, mid, cl):
    """A device that only a newer agent runs goes only to an agent whose caps say so (integration review 12-06): a device
    of several VMs (`multivm`: an older agent starts its control VM alone and says "running"), a Dynamips router
    (`dynamips_run`: an agent up to 0.7.20 said `dynamips` for a program on PATH and refused the type).
    -> None, or SpecError with the sentence."""
    q = spec.get("qemu") or {}
    need = ([("multivm", "is made of several VMs")] if spec.get("multivm") else []) + \
           ([("multivm", "is a Nokia node with a card line")] if q.get("smbios") and not spec.get("multivm") else []) + \
           ([("dynamips_run", "is a Dynamips router")] if spec.get("type") == "dynamips" else []) + \
           ([("ctr_init", "is a container that runs its own init (like cEOS)")] if (spec.get("ctr") or {}).get("init") else [])
    import mover
    arch = mover.uefi_of(q)                       # a UEFI guest: only where the agent has firmware for its arch (review C4)
    bus = mover.disk_bus(q)                       # a SATA or SCSI disk: only where the agent has its controller (A2-09)
    if not need and not arch and not bus:
        return
    try:
        m = next((p for p in cl.CTL.pool_members() if p["id"] == mid), None)
    except Exception:
        m = None
    caps = (m or {}).get("caps") or {}
    for cap, what in need:
        if not caps.get(cap):
            # ctr_init also needs the machine's cgroup v2 with nsdelegate (agent caps._ctr_init): an update alone may not do
            import autoplace
            cure = autoplace.CTR_INIT_NEEDS if cap == "ctr_init" else "update that machine's agent"
            raise clusterspec.SpecError(f"{spec.get('name') or 'this device'} {what} and the agent on {(m or {}).get('name') or mid} "
                                        f"cannot run it: {cure}, or place the device on another machine")
    if bus and m is not None:
        import autoplace
        if autoplace.lacks({"type": spec.get("type"), "disk_bus": bus}, {**caps, "kvm": True}) == "disk_bus":
            raise clusterspec.SpecError(f"{spec.get('name') or 'this device'} has a {'/'.join(bus)} disk and the agent on "
                                        f"{(m or {}).get('name') or mid} cannot give it that controller: update that machine's "
                                        "agent, or place the device on another machine")
    if arch and m is not None:                    # the planner's own rule (autoplace.lacks), its sentence (review of C4, item 7)
        import autoplace
        sec = bool((mover.uefi_need(q) or {}).get("secure"))
        dev = {"type": spec.get("type"), "uefi": arch, "uefi_secure": sec}
        why = autoplace.lacks(dev, {**caps, "kvm": True})
        mname = (m or {}).get("name") or mid
        tail = {"uefi": f"{mname} has no UEFI firmware for {arch}: install the OVMF (edk2) package there",
                "uefi_secure": f"{mname} has no UEFI firmware with secure boot for {arch}: install the OVMF (edk2) package that has it there",
                "uefi_old": f"the agent on {mname} cannot give it its firmware: update that machine's agent"}.get(why)
        if tail:
            raise clusterspec.SpecError(f"{spec.get('name') or 'this device'} boots with UEFI and {tail}, or place the device on another machine")


def screen_why(node, caps):
    """Why an agent with these capabilities cannot give this device its console, or "" (agent/display.py)."""
    import display
    return display.can_build(node, caps)


def screen_check(spec, node, mid, cl):
    """A device whose console is a screen goes only to an agent whose QEMU can show it (its caps say `display`): an older
    agent refuses it, one without that kind would start it with no screen. -> None, or SpecError with the sentence."""
    import display
    if not display.kind(node.get("console")):
        return
    try:
        m = next((p for p in cl.CTL.pool_members() if p["id"] == mid), None)
    except Exception:
        m = None
    why = display.can_build(node, (m or {}).get("caps"))
    if why:
        raise clusterspec.SpecError(f"{spec.get('name') or 'this device'} has a {node.get('console')} console and the machine "
                                    f"{(m or {}).get('name') or mid} cannot give it one: {why}")


def queue_machine(lab_id, n):
    """The machine whose ordered-start queue a device of this lab goes through: its member, or this server for a device
    it builds here and for one this machine's own agent runs (one host, one queue)."""
    import placement
    cl = _cluster()
    member = cl.member_of(lab_id, n) if cl else None
    host = placement.host_agent(cl.CTL.store.all()) if cl and member else None
    return clusterspec.MASTER if not member or (host and member == host["id"]) else member


def _int_or_none(v):
    try:
        return int(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def order_items(lab, lab_id, nodes, launch, wanted, refuse, tenant=None):
    """The ordered start's items for these devices: where each runs, its priority, how long its type took to get ready
    there (measured), how many CPUs and how much RAM it takes, whether its console can say it is ready (on the builder
    its start goes to: this server's own agent for a device placed nowhere yet)."""
    import autoplace, devtypes, enginetypes, placement
    view, cl = unl.view(lab.tree), _cluster()
    host = placement.host_agent(cl.CTL.store.all()) if cl else None
    store = _measures()
    prio, links, expect, info = {}, {}, {}, {}
    for n in nodes:
        nd = view["nodes"][n]
        t = devtypes.type_of(enginetypes.STORE, nd)
        member = cl.member_of(lab_id, n) if cl else None
        prio[n] = _int_or_none(nd.get("priority"))
        if prio[n] is None:
            prio[n] = _int_or_none((t.get("start") or {}).get("priority"))     # a type file's word may be a string
        links[n] = sum(1 for i in (nd.get("interfaces") or {}).values() if i.get("network_id"))
        got = store.get(t["id"], str(nd.get("image") or ""), member or clusterspec.MASTER) or {}
        expect[n] = got.get("ready_s")
        try:
            cpus = int(float(nd.get("cpu") or 1))
        except (TypeError, ValueError):
            cpus = 1
        info[n] = {"machine": clusterspec.MASTER if not member or (host and member == host["id"]) else member, "units": cpus,
                   "need_mb": autoplace.need_mb({"ram": nd.get("ram"), "type": nd.get("type")}),
                   "pattern": bool(devtypes.readiness_pattern(t, devtypes.builder_for(t, member))), "name": nd.get("name"),
                   "worst_s": got.get("worst_s"), "quick": got.get("worst_s") is not None and got["worst_s"] < QUICK_S}
    keys = order.rank_keys(prio, links, expect)
    return [order.Item(lab_id, n, launch=lambda n=n: launch(n), wanted=lambda n=n: wanted(n), refuse=lambda why, n=n: refuse(n, why),
                       key=keys[n], **info[n]) for n in nodes]


def agent_dir(lab_id, n):
    """Where the agent on this server keeps a device's own files (agent/launcher.py workdir, agent/twinax_agent.py state_dir)."""
    return os.path.join(os.environ.get("TWINAX_AGENT_DIR", "/var/lib/twinax-agent"), "labs", str(lab_id), str(int(n)))


def agent_holds(lab_id, n):
    """Has the agent on this server something this device saved (a disk, an IOL device's NVRAM, a container's layer)?"""
    try:
        return clusterspec.holds_files(agent_dir(lab_id, n))
    except ValueError:
        return False


def agent_builds(node):
    """Can an agent build this device at all: a type it has a builder for, on a console it serves (agent/launcher.py)? A
    text console for every type; a screen (vnc, spice, rdp: agent/display.py) for a QEMU device and a container."""
    import placement, display
    if node.get("type") not in placement.NEEDS:
        return False
    return display.canon(node.get("console")) == "telnet" or (bool(display.kind(node.get("console"))) and node.get("type") in ("qemu", "docker"))


def agent_kept(lab, lab_id, n, tenant, cl):
    """A device whose saved state is with this server's agent (agent_holds), when this agent cannot take its start: why,
    in one sentence, or None. Such a start fails; it never goes to another machine, where it would boot blank with nothing
    said (review of L5, items 1 and 2)."""
    if not agent_holds(lab_id, n):
        return None
    try:
        import placement
        try:
            node = unl.view(lab.tree)["nodes"].get(int(n)) or {}
        except Exception:
            node = {}
        name = node.get("name") or f"node {n}"
        host = placement.host_agent(cl.CTL.store.all()) if cl else None
        if not host or host.get("state") not in ("healthy", "degraded"):
            return (f"{name} was not started: its disk is with this server's agent, which does not answer and could not be "
                    f"started (an administrator: the twinax-agent service on the server); it is never started blank elsewhere")
        if not agent_builds(node) or not (host.get("caps") or {}).get(placement.NEEDS.get(node.get("type"), "-")):
            return no_builder(lab, n, cl) + "; its disk is with this server's agent, and it is never started blank elsewhere"
        return None
    except Exception:
        logging.exception("whose disk device %s/%s has could not be read", lab_id, n)
        return f"node {n} was not started: where its disk is could not be read (see the service's log)"


def master_choice(lab, lab_id, n, tenant, cl):
    """Where a start of device n "on this server" goes (placement.master_start, the one rule a start, a Move and a pin
    ask): this server's agent's member id, or None (nothing here builds it). Reads only: master_runtime places the device."""
    import placement
    node = unl.view(lab.tree)["nodes"].get(int(n)) or {}
    host = placement.host_agent(cl.CTL.store.all()) if cl else None
    caps = (host or {}).get("caps")
    return placement.master_start(host, node.get("type"),
                                  screen_ok=agent_builds(node) and not screen_why(node, caps))   # a screen this agent's QEMU cannot show


def master_runtime(lab, lab_id, n, tenant, cl):
    """A start on this server (no member holds the device): this server's own agent builds it, as on every other machine
    (the master is just a node). -> that agent's member id, with the device placed on it (a pin to this server stays one:
    placement.shown), or None: no agent here can build it (no_builder says why)."""
    try:
        cl.host_agent_soon()                            # just installed: its agent listens but is not paired yet (12-06)
        mid = master_choice(lab, lab_id, n, tenant, cl)
        if mid is None:
            return None
        host = {"id": mid}
        if str(int(n)) in cl.CTL.placement.pins(lab_id):
            cl.CTL.placement.set(lab_id, n, host["id"])
        else:
            cl.CTL.placement.set_auto(lab_id, [n], {n: host["id"]})
        return host["id"]
    except Exception:
        logging.exception("start of node %s in lab %s: this server's agent not chosen", n, lab_id)
        return None


def no_builder(lab, n, cl):
    """The sentence for a start nothing on this server can make (no builder is installed and the agent here does
    not take the device): which of the two it is, and what to do."""
    import placement, display
    try:
        node = unl.view(lab.tree)["nodes"].get(int(n)) or {}
    except Exception:
        node = {}
    name, typ = node.get("name") or "this device", node.get("type") or "this kind of"
    try:
        host = placement.host_agent(cl.CTL.store.all()) if cl else None
    except Exception:
        host = None
    if typ not in placement.NEEDS:
        return f"{name} is a {typ} device: twinax lab has no builder for that type on this server yet"
    if display.canon(node.get("console")) != "telnet" and not agent_builds(node):
        return f"{name} has a {node.get('console')} console and was not started: twinax lab has no console of that kind"
    if not host or host.get("state") not in ("healthy", "degraded"):    # first: an agent that is away has no caps to judge a screen by
        return (f"{name} was not started: the twinax lab agent on this server does not answer and could not be started "
                f"(an administrator: the twinax-agent service on the server), and nothing else here builds devices")
    if display.canon(node.get("console")) != "telnet":
        why = screen_why(node, host.get("caps"))
        if why:
            return f"{name} has a {node.get('console')} console and was not started: {why}"
    return f"{name} was not started: this server cannot run {placement.need_kind(typ)}: it has no {placement.need_word(placement.NEEDS[typ])}"


def without_image(lab, nodes):
    """{node: why} of the devices asked to start whose image is not on this server: they stay off, take no memory of the plan, and the
    rest starts (owner, 12-20). An image whose name twinax refuses is left to its own start, which says to rename it."""
    try:
        import ctrimage
        import imagepaths
        import store
        all_, up = unl.view(lab.tree)["nodes"], remote_running(lab)
        asked = {n: all_[n] for n in nodes if n in all_ and n not in up}
        files = {n: d for n, d in asked.items() if d.get("type") != "docker" and imagepaths.NAME_OK.match(str(d.get("image") or ""))}
        gone = {(r["type"], r["image"]) for r in store.lab_images(files, core.ADDONS, ()) if not r["installed"]}
        root = os.path.join(core.DATA, "engine", "ctr")
        gone |= {("docker", i) for i in ctrimage.absent({d["image"] for d in asked.values() if d.get("type") == "docker" and d.get("image")}, root)}
        return {n: f"its image {d['image']} is missing on this server" for n, d in asked.items() if (d.get("type"), d.get("image")) in gone}
    except Exception as e:                        # this look only spares a start that cannot work: it never stops one
        logging.getLogger("engine").warning("images of the lab not looked at before the start: %s", e)
        return {}


def admit(lab, nodes, tenant, still=None):
    """Placement for a start (spec 5.3): -> ({node: member id} planned, {node: reason} skipped). Never refuses the start:
    devices that fit start, the others are reported with why. Single machine: ({}, {}), the old path, no scoring."""
    cl = _cluster()
    if cl is None or not cl.CTL.has_usable_satellite():
        return {}, {}
    import autoplace
    view = unl.view(lab.tree)
    run = remote_running(lab, wanted_only=True)
    # every type an agent builds is offered to the agents, whatever its type file says of builders: this server's own
    # agent is one of them (the master is just a node)
    offered = [n for n in nodes if n in view["nodes"] and n not in run and agent_builds(view["nodes"][n])]
    lab_id = lab.tree.getroot().get("id")
    # nor one whose disk is with this server's agent while that agent cannot take it: its start says why (work_on)
    offered = [n for n in offered if not agent_kept(lab, lab_id, n, tenant, cl)]
    table = outside_table(lab_id)
    serial = {n for pair in serial_pairs(lab) for n in pair}
    devs = [plan_dev(lab, lab_id, view, n, table, serial) for n in offered]
    if not devs:
        return {}, {}
    return cl.CTL.plan_start(lab.tree.getroot().get("id"), devs, autoplace.neighbours(view),
                             together=serial_pairs(lab), still=still)


def announce_placement(lab, nodes, by):
    """Tell every open editor where devices run now ({node: member id | None}); the canvas badges follow."""
    cl = _cluster()
    if cl is None:
        return
    where = cl.CTL.where(lab.tree.getroot().get("id")) or {}
    pins = {}
    try:                                          # the pin itself too (also a pin to this machine, which `where` does not show):
        import placement                          # the device popup then never has to ask for it
        host, lab_id = placement.host_agent(cl.CTL.store.all()), lab.tree.getroot().get("id")
        have = {str(n): placement.shown(m, host) for n, m in cl.CTL.placement.pins(lab_id).items()}
        pins = {str(n): have.get(str(n)) for n in nodes}
    except Exception:
        pass
    lab.emit({"op": "placement", "nodes": {str(n): where.get(str(n)) for n in nodes}, **({"pins": pins} if pins else {})}, by)


def _cluster():
    """The cluster module when it is running on this master, else None (single machine, or tests)."""
    m = sys.modules.get("cluster")
    return m if m is not None and getattr(m, "CTL", None) else None


def _image_files(kind, image):
    if kind == "ctr":                                 # a container image: its files as one archive + what it runs (made once per version)
        import ctrimage
        try:
            return ctrimage.ensure(image, os.path.join(core.DATA, "engine", "ctr"))
        except ctrimage.ImageError as e:
            raise clusterspec.SpecError(str(e))
    import imagepaths                                 # twinax's image folder, then the legacy one while it is there (contract C5)
    return imagepaths.files_of(kind, image, legacy=core.ADDONS)


def _remote_spec(lab, lab_id, n, tenant, cookie, cl, place=None, checks=True):
    """The launch spec of node n for its member (clusterspec.build; a SpecError becomes the failure reason).
    `place` = {node: member} to build it for (a live move builds the spec as it will be on the target). `checks` False:
    the spec of a device as it runs now, for the Move popup and a move's offer (full review 12-06, C7): what its own
    machine could not start again (an agent older than a newer check) must not hide where it can go."""
    view = dyn_view(lab, unl.view(lab.tree))    # serial ends (remote_id, remote_if) are in the view since L2e
    node = view["nodes"].get(int(n)) or {}
    where = place if place is not None else cl.CTL.placement.lab(lab_id)
    vendor = _cpu_vendor_of(cl, where.get(str(n)) or where.get(int(n)))
    tpl = run_options(node["template"], cookie, vendor) if node.get("template") else {}
    if checks and vendor == "AuthenticAMD" and (tpl or {}).get("needs_cpu") == "intel":     # it ran for ever and never became a router (Duet D-113)
        raise clusterspec.SpecError("this device needs a machine with an Intel processor, and this one is AMD")
    import devtypes, enginetypes                # the one resolver: type + image + node -> launch spec (members never see a type file)
    try:                                        # one port per device, kept (A2): its MACs and loopback ends are made from it
        port = core.device_port(lab_id, n, tenant)
    except ValueError as e:
        raise clusterspec.SpecError(str(e))
    who = lambda m: port if int(m) == int(n) else core.device_port(lab_id, m, tenant)       # a serial link's other end too
    spec = devtypes.resolve(enginetypes.STORE, lab_id, view, n, who, tpl or {}, port, where, cl.CTL.addr_of, _image_files,
                            running=remote_running(lab), also=_also(cl, lab_id),
                            day0=day0_delivery(lab, lab_id, view, n, tpl))
    mid = where.get(str(n)) or where.get(int(n))
    import l6d_multivm
    if spec.get("qemu") and not tpl:            # a family twinax has no definition of: it started with no options and no
        raise clusterspec.SpecError(             # KVM, crawled or never booted, and nothing said why (audit 12-13, D1-13)
            f"{node.get('name') or 'this device'} is of the family {node.get('template') or '(none)'}, which twinax lab has no "
            f"definition of here: add one in Images > Templates, or change the device's template")
    if spec.get("qemu") and l6d_multivm.is_bundle(node.get("template")) and not spec.get("multivm"):
        raise clusterspec.SpecError(f"{node.get('name') or 'this device'} is made of several VMs and twinax lab has no definition of "
                                    f"its parts here: it would start its control VM alone")     # review C11: never half a device
    if checks:
        if spec.get("day0"):
            day0_check(spec, mid, cl)
        if (spec.get("iol") or {}).get("links"):
            serial_check(spec, mid, cl)
        screen_check(spec, node, mid, cl)
        agent_check(spec, mid, cl)
        l6f_ovs.check(spec, mid, cl)               # on an Open vSwitch network: only a machine that has OVS
    if spec.get("ports"):
        spec["ports"] = outside_ports(spec["ports"], view, n, lab_id)        # outside networks by tag, not by interface
        spec["ports"] = links.annotate(spec["ports"], n, _link_wants(lab_id, view) or {})   # each port's link values (step 6)
    if spec.get("qemu") and mid and mid != clusterspec.MASTER:
        try:
            mask = cl.CTL.cpu_mask_of(mid)                 # `-cpu host` minus the flags a same-maker machine lacks: the device can move live
            if mask:
                spec["qemu"]["cpu_mask"] = mask
        except Exception:
            logging.exception("cluster: cpu mask")
    try:
        import conrecm
        spec["record"] = conrecm.lab_records(lab_id)       # the lab's recording switch, said with every start (CB-26, D14)
    except Exception:
        logging.exception("recording switch not read")
    return spec


def _learn_refusal(cl, lab, n, member, res):
    """A start on a member ended: tell the cluster what the device's type calls a refusal (cluster.Controller.learn)."""
    try:
        import devtypes, enginetypes
        node = unl.view(lab.tree)["nodes"].get(int(n)) or {}
        pattern = (devtypes.type_of(enginetypes.STORE, node).get("refusal") or {}).get("pattern")
        if pattern or res.get("ok"):
            cl.CTL.learn(member, str(node.get("image") or ""), pattern, res)
    except Exception:
        logging.exception("refusal note failed for node %s", n)


def resolve_note(lab, lab_id, n, tenant, member):
    """Every start, on whatever machine and builder, goes through the resolver; what it decided is one log line.
    For a device built on the master nothing else is needed from it."""
    try:
        import devtypes, enginetypes
        mid = member or clusterspec.MASTER
        view = unl.view(lab.tree)
        node = view["nodes"].get(int(n)) or {}
        t = devtypes.type_of(enginetypes.STORE, node)
        if node.get("image"):
            devtypes.image_record(enginetypes.STORE, t["id"], node["image"], _image_files, node.get("type") or "qemu")
        enginetypes.log.info("resolve node=%s type=%s image=%s builder=%s machine=%s", n, t["id"], node.get("image") or "-", devtypes.builder_for(t, mid), mid)
    except Exception:
        logging.exception("resolve note failed for node %s", n)


def lab_now(path, lab_id):
    """The engine's own copy of lab `lab_id`, by its path, or by its id when the file has another name by now (or that name
    is another lab's). None when it is found nowhere."""
    for again in (False, True):
        try:
            if again:
                core._labids["at"] = 0
                path = core.LABS + core.lab_paths({lab_id})[lab_id]
            lab = engine.get(path)
            if not lab.gone and lab.tree.getroot().get("id") == lab_id:
                return lab
        except Exception:                      # no file of that name now: looked up by its id, then given up
            pass
    return None


_refreshing = {}               # lab id -> its lock: see refresh_cluster


def refresh_cluster(lab, tenant, cookie=None):
    """After any device starts or stops (or a cable changes): recompute the ports of every device running on a member
    (their tunnel ends depend on who else is up on the network; the master's own agent is one of them). A changed entry
    bumps that member's desired_v, so its agent adds or removes tunnels in place: no device restarts. Never raises.
    One pass of a lab at a time, the lab read inside it: a pass that had read a cable wrote it back after another pass had
    taken it away, and the traffic of an unplugged cable went on (G step 5 review, item 4)."""
    cl = _cluster()
    if cl is None:
        return
    try:
        lab_id = lab.tree.getroot().get("id")
        with _refreshing.setdefault(lab_id, threading.RLock()):
            # a long start or a move holds the copy it began with, which the engine may have let go since: read as it is now
            _refresh_ports(cl, getattr(lab, "path", None) and lab_now(lab.path, lab_id) or lab, lab_id)
    except Exception:
        logging.exception("cluster: could not refresh the remote ports")


def _refresh_ports(cl, lab, lab_id):
    try:
        view = dyn_view(lab, unl.view(lab.tree))
        place = cl.CTL.placement.lab(lab_id)
        # a machine that has not said yet what it runs (just after a service start): every device counts, or the lab's cables
        # between machines are taken down. Asked before and after the reading: a first report can land in between.
        unknown = lambda: hasattr(cl.CTL, "unknown") and cl.CTL.unknown(lab_id)
        before, run = unknown(), remote_running(lab)
        if before or unknown():
            run = None
        also = _also(cl, lab_id)
        wants = _link_wants(lab_id, view)
        counted = _counted(view)                       # the port counts its start used (devtypes.port_count), never 1 by default
    except Exception:
        logging.exception("cluster: could not refresh the remote ports")
        return
    for mid in {m for m in list(place.values()) + list(also.values()) if m != clusterspec.MASTER}:
        try:
            entries = cl.CTL.desired.get(mid)["devices"]
        except Exception:
            logging.exception("cluster: the devices wanted on %s were not read for their ports", mid)
            continue
        for e in entries:
            try:                                       # one device's bad entry never leaves the others (and the master's tunnels)
                if e["lab"] != lab_id or int(e["node"]) not in view["nodes"]:     # unwired (full review 12-06, C9)
                    continue
                if place.get(str(int(e["node"])), clusterspec.MASTER) != mid and also.get(int(e["node"])) != mid:
                    continue                                   # a held copy (a warm target booting unwired): its own move wires it
                # each entry as seen from the machine it is on (a live move's target is not where the placement says yet)
                own = lambda m, p=int(e.get("console_port") or 0): p      # its MACs as it started (from its own port, A2)
                fresh = clusterspec.ports_of(lab_id, counted, e["node"], own, {**place, str(int(e["node"])): mid}, cl.CTL.addr_of, run, also)
                fresh = outside_ports(fresh, view, e["node"], lab_id, started=e["ports"])     # outside tags as started
                fresh = links.annotate(fresh, e["node"], wants) if wants is not None else _keep_links(fresh, e["ports"])     # link values
                if fresh != e["ports"]:
                    # change, never put: a stop's unwant (or a wipe) landing since the snapshot above must not be undone by
                    # this write (put adds the entry back and cancels a pending wipe; review 2 of 5c, finding 1)
                    cl.CTL.desired.change(mid, lab_id, e["node"], lambda cur, fresh=fresh: {**cur, "ports": fresh})
            except Exception:
                logging.exception("cluster: the ports of node %s on %s were not refreshed", e.get("node"), mid)


def links_applied(lab_id, node, machine, sigs):
    """A member says a device's link values are true there now (its report's fingerprints changed): the lab's editors
    and a held wait (/v1/.../wait?until=settled) hear it as one event, so nobody polls for a link verb to be done."""
    try:
        rel = core.lab_paths({lab_id}).get(lab_id)
        if rel:
            engine.get(core.LABS + rel).emit({"op": "link_state", "node": int(node), "applied": dict(sigs), "machine": machine}, "engine")
    except Exception:
        logging.exception("link note failed for %s/%s", lab_id, node)


def day0_delivery(lab, lab_id, view, n, tpl=None):
    """The day-0 files twinax's builder gives node n at its first boot (day0files): None when its type takes none. A store
    that cannot be read costs the files, never the start (said in the journal).
    A type that names no day-0 file of its own: the lab's saved config by its family's definition (cfgrunner.delivery: a
    config disk, a start file, a container's network lines), `tpl` = the run options of the machine it starts on. A
    definition twinax cannot carry out refuses the start with its sentence: never a device booted blank in silence."""
    try:
        import day0files, devtypes, enginetypes
        node = (view.get("nodes") or {}).get(int(n)) or {}
        t = devtypes.type_of(enginetypes.STORE, node)
        if not day0files.declared(t):
            import cfgrunner
            try:
                tpl_of = node.get("template")
                if node.get("type") == "docker" and cfgrunner.methods(tpl_of)[0].get("kind") in (None, "none"):
                    tpl_of = "docker"                        # an imported container type that says nothing of configs: its network lines, as cfgrunner.ways says
                return cfgrunner.delivery(tpl_of, lab_id, n, unl.startup_config(lab.tree, n), str(node.get("config")) == "1", tpl or None)
            except cfgrunner.ConfigError as e:
                raise clusterspec.SpecError(f"{node.get('name') or 'this device'}: its saved config cannot be given to it: {e}")
        text, on = unl.startup_config(lab.tree, n), str(node.get("config")) == "1"
        own = day0files.store().delivery(lab_id, n, t, node.get("name"), text, on)
        if node.get("type") == "docker" and not any(f["lab_config"] for f in day0files.declared(t)):
            import cfgrunner                                 # a service (DNS, RADIUS): its saved network lines go beside its own files
            if net := cfgrunner.delivery("docker", lab_id, n, text, on):
                return {**(own or {}), "files": [*((own or {}).get("files") or []), *net["files"]], "config": 1}
        return own
    except clusterspec.SpecError:
        raise
    except Exception:
        logging.exception("day-0 files of %s/%s not read", lab_id, n)
        return None


def day0_check(spec, mid, cl):
    """A device with day-0 files goes only to an agent that gives them (its caps say `day0`, with each way the files need):
    an older agent would start it without them, in silence (review 1, item 8). -> None, or SpecError with the sentence."""
    try:
        m = next((p for p in cl.CTL.pool_members() if p["id"] == mid), None)
    except Exception:
        m = None
    need = sorted({f.get("how") for f in spec["day0"].get("files") or []})
    if clusterspec.day0_why(spec, (m or {}).get("caps") if m else None):
        name = (m or {}).get("name") or mid
        raise clusterspec.SpecError(f"{spec.get('name') or 'this device'} has day-0 files ({', '.join(need)}) and the agent on {name} "
                                    f"cannot give them: update that machine's agent, or place the device on another machine")


_day0_said = {}                # (lab id, node) -> the last day-0 result said for it (one event per change, never per report)
_machine_said = {}             # (lab id, node) -> (asked, runs) said for it
_cloud_said = {}               # (lab id, node, machine) -> the cloud-wait sentence said for it ("" once it connected)


def machine_seen(lab_id, node, machine, asked, runs):
    """A device runs on another machine type than its saved options name (the QEMU on that machine no longer has the
    saved one, and the nearest of its family was taken: owner's answer of 12-08). Said once on the lab, never silent
    (audit 12-08, M66)."""
    key, sig = (lab_id, int(node)), (asked, runs)
    if _machine_said.get(key) == sig:
        return
    _machine_said[key] = sig
    try:
        rel = core.lab_paths({lab_id}).get(lab_id)
        if rel:
            engine.get(core.LABS + rel).emit({"op": "machine_type", "node": int(node), "asked": asked, "runs": runs, "machine": machine}, "engine")
    except Exception:
        logging.exception("machine type note failed for %s/%s", lab_id, node)


def cloud_wait_seen(lab_id, node, machine, said, op="cloud_wait"):
    """A running device's cloud waits on its peer (a host tap another program holds, a UDP tunnel that cannot open:
    agent/outside.relay): said once on the lab, and once more when it connects; only the journal said it before (12-10).
    Per machine (a move's two ends report one device); said None = not running there: forgotten, its next start says it."""
    key = (lab_id, int(node), machine, op)
    if said is None:
        _cloud_said.pop(key, None)
        return
    if _cloud_said.get(key, "") == said:
        return
    _cloud_said[key] = said
    try:
        rel = core.lab_paths({lab_id}).get(lab_id)
        if rel:
            engine.get(core.LABS + rel).emit({"op": op, "node": int(node), "said": said}, "engine")
    except Exception:
        logging.exception("%s note failed for %s/%s", op, lab_id, node)


def disk_wait_seen(lab_id, node, machine, said):
    """A device that stands still because its machine's disk is full: said once on the lab, and once when it runs on (A-01)."""
    cloud_wait_seen(lab_id, node, machine, said, op="disk_wait")


def day0_seen(lab_id, node, machine, d0):
    """A machine says what became of a device's day-0 files at its start (applied, failed, skipped): one `day0` event on
    the lab, so the device's popup and scripts hear it."""
    key, sig = (lab_id, int(node)), (d0.get("result"), d0.get("boot"))
    if _day0_said.get(key) == sig:
        return
    _day0_said[key] = sig
    try:
        rel = core.lab_paths({lab_id}).get(lab_id)
        if rel:
            engine.get(core.LABS + rel).emit({"op": "day0", "node": int(node), "result": d0.get("result"), "machine": machine,
                                              **({"reason": d0["reason"]} if d0.get("reason") else {}),
                                              **({"files": d0["files"]} if d0.get("files") else {})}, "engine")
    except Exception:
        logging.exception("day-0 note failed for %s/%s", lab_id, node)
    try:                                           # a first boot: what its family still needs once it is up (its console steps,
        import cfgrunner                           # the look for "the device took its config disk"), once per boot
        cfgrunner.RUNNER.booted(lab_id, node, machine, d0)
    except Exception:
        logging.exception("saved config of %s/%s after its boot not started", lab_id, node)


def _port_count(node):
    """devtypes.port_count with the engine's types (1 more port than nothing when the types cannot be read)."""
    try:
        import devtypes, enginetypes
        return devtypes.port_count(enginetypes.STORE, node)
    except Exception:
        return clusterspec._int(node.get("ethernet"), 1)


def _counted(view):
    try:
        import devtypes, enginetypes
        return devtypes.counted_view(enginetypes.STORE, view)
    except Exception:
        logging.exception("port counts not filled in")
        return view


_udp_lock = threading.Lock()


def udp_allowed():
    """{lab id: the UDP tunnel clouds an administrator added in it}. {} when there is none or it cannot be read: such a
    tunnel stays closed."""
    import placement
    return {k: v for k, v in placement.load_json(os.path.join(core.DATA, "engine", "udp-clouds.json")).items() if isinstance(v, list)}


def allow_udp(lab_id, tag):
    import placement
    with _udp_lock:
        got = udp_allowed()
        if tag not in got.get(lab_id, []):
            placement.save_json(os.path.join(core.DATA, "engine", "udp-clouds.json"), {**got, lab_id: [*got.get(lab_id, []), tag]})


def outside_ports(ports, view, n, lab_id, started=None):
    """A device's ports with their outside networks (outside.annotate). A UDP tunnel opens a port of the machine, and a
    lab file brings any network type, however it came (an import, the API, a restore): only one an administrator added in
    this very lab is opened (re-audit 12-14, E2-04). At a start the device says so; a running one's port goes to nothing."""
    import outside
    out = outside.annotate(ports, view, n, outside_table(lab_id), **({"started": started} if started is not None else {}))
    closed = {p["outside"] for p in out if str(p.get("outside") or "").startswith("udp:")}
    closed -= set(udp_allowed().get(lab_id, ())) if closed else set()
    if closed:
        why = f"its cloud {sorted(closed)[0]} is a UDP tunnel, which opens a port on the machine: an administrator has to add that cloud in this lab"
        if started is None:
            raise clusterspec.SpecError(why)
        logging.warning("%s/%s: %s", lab_id[:8], n, why)
        # "outside" stays, with nothing in it: without the key the next refresh took the port for one started on a lab
        # network, and wired it to that (readers 12-15, T3)
        out = [{**p, "outside": None} if p.get("outside") in closed else p for p in out]
    return out


def outside_table(lab_id):
    """The lab's names for its outside networks ({"pnet1": "<tag>"}): what Cloud1..8 are, fixed once for every lab
    (hostnets.legacy_table, M80), under the lab's own table (data/engine/outside/<lab>.json); {} without either."""
    import outside, hostnets
    if not getattr(core, "DATA", None):
        return {}
    return {**hostnets.legacy_table(os.path.join(core.DATA, "engine", "clouds.json")),
            **outside.read(os.path.join(core.DATA, "engine", "outside", f"{lab_id}.json"))}


def _link_wants(lab_id, view):
    """{(node, iface): what that port's link must apply} from the master's link store; {} when the lab has none; None
    when the store could not be read: then nothing is changed (a port with no `link` would be neutralised on its agent,
    lifting every stop while the store still says "stopped"; review 2 of part 6, finding 4)."""
    try:
        st = links.store()
        if not st.has(lab_id):
            return {}
        import engineobj
        return links.by_port(st, lab_id, engineobj.link_table(view))
    except Exception:
        logging.exception("links: the lab's link values could not be read; each device keeps the ones it has")
        return None


def _keep_links(fresh, current):
    """The ports as refreshed, each with the `link` it has now (the link store could not be read this time)."""
    now = {int(p["iface"]): p.get("link") for p in current or ()}
    return [{**p, "link": now[int(p["iface"])]} if now.get(int(p["iface"])) is not None else {k: v for k, v in p.items() if k != "link"}
            for p in fresh]


def _also(cl, lab_id):
    """{node: member} where a device is ALSO wired right now (a live move's target before the switch); {} when none."""
    try:
        return cl.CTL.mover.also(lab_id)
    except Exception:
        return {}


_tpl_cache = {}               # template -> (fetched at, template data): its options change only when images are added
TPL_TTL = 60
FIRSTMAC_TEMPLATES = ("bigip", "firepower6", "firepower", "linux")   # these get a generated first MAC
MAX_NODE_ID = 255             # no more nodes per lab (twinaxnames.MAX_NODE)


def _cpu_vendor_of(cl, mid):
    """The CPU maker of the machine a device goes to, as that machine's caps say it (None: not known, this server's)."""
    try:
        return next(((p.get("caps") or {}).get("cpu_vendor") for p in cl.CTL.pool_members() if p["id"] == mid), None)
    except Exception:
        return None


def run_options(t, cookie=None, vendor=None):
    """The run options of one device family, in the shape the builders read (`{"options": {key: {"value": v}}}`,
    clusterspec._opt): twinax lab's own definition when there is one (devdefs, the variant of the CPU maker of the machine
    the device runs on: `vendor`, from its caps; this server's when None), else the template data as before. The one
    place a start takes them from."""
    try:
        import devdefs
        if vendor is None:
            import caps
            vendor = caps._cpu_vendor()
        import l6d_multivm                        # a device made of several VMs: twinax's own bundle over the part families
        tpl = l6d_multivm.definition(str(t), vendor or "") or devdefs.get(str(t), vendor or "")
        if not tpl:                               # a VM type with none of its own runs as the family it is based on: a Linux host
            import devtypes, enginetypes          # as linux (12-21: its start was refused, "no definition of here"). A container type
            nt = enginetypes.STORE.get(str(t)) if devtypes.ID_OK.match(str(t)) else None      # needs none, and docker's says console rdp
            tpl = devdefs.get(nt["base"], vendor or "") if nt and nt.get("node_type") == "qemu" and nt.get("base") not in (None, "", t) else None
        if tpl:
            return tpl
    except Exception:                             # no definitions here (or one that cannot be read): the template, as before
        if "devdefs" in sys.modules:
            logging.exception("device definition %s not read", t)
    return template_data(t, cookie)


def template_data(t, cookie):
    """The data of one template (its default options). Each answer is also kept on disk: a start with nobody signed
    in (the replay after a reboot) has no session to ask with, and uses the copy."""
    if t in l6f_switches.TYPES:                       # the built-in switches: twinax's own definition, nothing to ask
        return l6f_switches.template(t)
    hit = _tpl_cache.get(t)
    if hit and time.time() - hit[0] < TPL_TTL:
        return hit[1]
    kept = os.path.join(core.DATA, "engine", "templates", f"{t}.json") if re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", str(t)) else None
    tpl = (core.eve(f"/api/list/templates/{t}", cookie) or {}).get("data") if cookie else None
    if tpl:
        _tpl_cache[t] = (time.time(), tpl)
        if kept:
            try:
                os.makedirs(os.path.dirname(kept), exist_ok=True)
                with open(kept + ".tmp", "w") as f:
                    json.dump(tpl, f)
                os.replace(kept + ".tmp", kept)
            except OSError:
                pass
    elif kept:
        try:
            with open(kept) as f:
                tpl = json.load(f)
        except (OSError, ValueError):
            tpl = None
    return tpl


def _int(v, default=0):
    """PHP's (int) cast: leading digits count, anything else is 0."""
    m = re.match(r"\s*[+-]?\d+", str(v if v is not None else ""))
    return int(m.group()) if m else default


def _listed(opt):
    """The allowed values of a template option (a list or a name -> label map)."""
    lst = (opt or {}).get("list")
    if isinstance(lst, dict):
        return [str(k) for k in lst]
    return None if lst is None else [str(x) for x in lst]


def forget_files(lab_id, node):
    """Every machine's files of this device number and the server's copy of its disk go (a deleted device, or a number
    a new device takes that still has some). -> None, or the sentence of what could not be deleted now. Never raises."""
    cl = _cluster()
    if cl is None:
        return None
    try:
        why = cl.CTL.wipe_everywhere(lab_id, int(node))
        cl.CTL.sync.forget(lab_id, int(node))
        return why
    except Exception as e:
        logging.exception("files of %s/%s not deleted", lab_id, node)
        return str(e)


def leftovers(lab_id, node):
    """Does any machine (or the server's copy) still keep files of this device number?"""
    cl = _cluster()
    if cl is None:
        return False
    try:
        return bool(cl.CTL.desired.keepers(lab_id, int(node))) or cl.CTL.sync.as_of(lab_id, int(node)) is not None \
            or agent_holds(lab_id, int(node))
    except Exception:
        return False


def node_deleted(lab_id, nid):
    """Everything a deleted device left goes aside or away, for the canvas's delete and the compatibility API's alike (that one
    skipped all but the files: final review 12-09, helper item 13)."""
    try:                                          # its kept state and reason: a new device given the same id is never
        import enginev1                           # born "failed" (review 12-02)
        enginev1.SINCE.forget(lab_id, int(nid))
    except Exception:
        logging.exception("state of deleted node %s not forgotten", nid)
    t = _end_wait(lab_id, nid)
    if t is not None:                             # a start it was waiting to make for its boot delay (A15)
        t.cancel()
    try:                                          # its day-0 files: kept aside, never inherited by a new device with the
        import day0files                          # same number (part 7)
        day0files.store().set_aside(lab_id, int(nid))
    except Exception:
        logging.exception("day-0 files of a deleted node not set aside")
    try:                                          # its snapshot records, the same way (final review 12-09, Opus 2)
        import snapshots
        snapshots.set_aside(lab_id, int(nid))
    except Exception:
        logging.exception("snapshot records of a deleted node not set aside")
    # what it saved on every machine (disks, NVRAM, a container's layer) and the server's copy of its disk: a new device
    # given its number booted from them (second pass 12-08, P-11). A deleted device is not undone (the app records no
    # undo for it: its disk and config go, as on the old platform)
    threading.Thread(target=forget_files, args=(lab_id, int(nid)), daemon=True, name="forget-deleted").start()


def number_given(lab_id, nid):
    """Before device number `nid` is given out (the canvas's add and the compatibility API's): a new device never boots what a
    deleted one of its number left (one deleted before this rule, or whose deletion is still going), nor lists its
    snapshots (one deleted before 12-09, or dropped by a restore). Fail 409 when its files cannot be deleted now."""
    _snap_aside(lab_id, nid)
    if leftovers(lab_id, nid):
        why = forget_files(lab_id, nid)
        if why:
            raise Fail(409, f"device number {nid} still has files of a deleted device that could not be deleted now "
                            f"({why}); try again shortly")


def _snap_aside(lab_id, node):
    """The snapshot records an earlier device of this number left: set aside before the number is given out (Opus 2)."""
    try:
        import snapshots
    except Exception:                                # a build without snapshots keeps no records
        return
    try:
        snapshots.set_aside(lab_id, int(node))
    except OSError:
        logging.exception("snapshot records of node %s not set aside", node)
        raise Fail(409, f"device number {node} still has snapshots of a deleted device that could not be set aside now; try again shortly")


def _free_ids(taken, n):
    out, i = [], 1
    while len(out) < n:
        if i not in taken:
            out.append(i)
        i += 1
    return out


def new_names(base, have, n):
    """The first free numbered names for `n` new devices of one type: VPC1, VPC2; a name that ends in a digit takes a dash
    (vIOS-L2-1). Two devices added one after the other were both "VPC", on the drawing and in the console tabs (look row 74)."""
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", str(base or "")).strip("-") or "Node"
    if base[-1].isdigit():
        base += "-"
    low, out, i = {str(h).lower() for h in have}, [], 1
    while len(out) < n:
        if f"{base}{i}".lower() not in low:
            out.append(f"{base}{i}")
        i += 1
    return out


def build_nodes(t, tpl, op, taken, tenant, have=()):
    """The <node> attributes to write for `count` new nodes, or None when this template needs
    something we do not re-implement (dynamips, a missing value): the caller then asks the template route.
    `have`: the names the lab's devices have now."""
    typ, opts = tpl.get("type"), tpl.get("options") or {}
    if typ not in ("qemu", "vpcs", "iol", "docker") + l6f_switches.TYPES:
        return None
    body = {k: v.get("value") for k, v in opts.items() if v.get("value") is not None}
    for k in ("image", "icon", "ram", "cpu", "ethernet"):
        if op.get(k) is not None:
            body[k] = op[k]
    name = str(op["name"]) if op.get("name") else str(body.get("name") or "")
    count = max(1, int(op.get("count") or 1))
    left0, top0 = int(op.get("left") or 0), int(op.get("top") or 0)
    ids = _free_ids(taken, count)
    if ids[-1] > MAX_NODE_ID:
        return None
    if typ in ("qemu", "iol", "docker") and body.get("ethernet") is None:
        return None
    images = _listed(opts.get("image")) or []
    from eveapi.labdoc import IMAGE_NAME              # one rule with the EVE-compatible route (LF-19)
    from eveapi.php import natural_key
    asked = str(op["image"]) if op.get("image") is not None else ""
    image = str(body["image"]) if body.get("image") is not None and str(body["image"]) in images else (max(images, key=natural_key) if images else "")   # the newest: 15.10 after 15.9
    if asked and asked not in images and typ != "vpcs" and IMAGE_NAME.fullmatch(asked):
        image = asked                                 # named but not installed: kept, so "Missing images" lists it (LF-19)
    icons = _listed(opts.get("icon"))
    from eveapi.backend import ICON_NAME             # a name without a file is kept, drawn by its kind (Backend.icon_ok)
    icon = str(body["icon"]) if body.get("icon") is not None and (icons is None or str(body["icon"]) in icons or ICON_NAME.fullmatch(str(body["icon"]))) else "Router.png"
    if typ == "iol" and op.get("icon") is None and re.search(r"l2(?=[-_.])", image, re.I):
        icon = "Switch-2D-L3-Generic-S.svg"           # a switch image (lib/format.js iolLabel): drawn as one (final audit, agy F-27)
    config = body.get("config")
    config = str(config) if config is not None and (str(config) in ("0", "1") or str(config) in (_listed(opts.get("config")) or [])) else "0"
    delay = _int(body.get("delay"))
    delay = delay if delay >= 0 else 0
    ram = _int(body.get("ram"))
    ram = ram if ram > 0 else 1024
    out = []
    names = None if op.get("name") else new_names(l6f_switches.INFO[typ]["stem"] if typ in l6f_switches.TYPES else name, have, count)
    for i, nid in enumerate(ids):
        left = left0 + (i % 5) * 60 if i else left0
        top = top0 + (i // 5) * 80 if i else top0
        nm = names[i] if names else name + str(nid) if name == "R" or count > 1 else name
        if not re.fullmatch(r"[A-Za-z0-9_-]+", nm):
            nm = f"Node{nid}"
        a = {"id": nid, "name": nm, "type": typ, "template": t, "image": image}
        if typ == "qemu":
            console = str(body.get("console") or "telnet")
            from eveapi.labdoc import CONSOLES
            if console not in CONSOLES:
                console = "telnet"
            cpu = _int(body.get("cpu"), 1)
            eth = _int(body.get("ethernet"))
            uuid = str(body.get("uuid") or "")
            if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", uuid):
                uuid = str(_uuid.uuid4())
            mac = str(body.get("firstmac") or "")
            if not re.fullmatch(r"([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", mac):
                mac = f"00:50:{tenant:02x}:{nid // 512:02x}:{nid % 512:02x}:00" if t in FIRSTMAC_TEMPLATES else ""
            a.update(console=console, cpu=cpu if cpu > 0 else 1, cpulimit=_int(body.get("cpulimit"), 1), ram=ram,
                     ethernet=eth if eth > 0 else 4, uuid=uuid, firstmac=mac)
            for k, default in (("qemu_options", ""), ("qemu_version", "2.4.0"), ("qemu_arch", ""), ("qemu_nic", "")):
                v = str(body.get(k) or default)
                if v:
                    a[k] = v
            import l6d_multivm                   # Nokia: its address and card line; a licence only when the user gives one
            a.update(l6d_multivm.node_attrs(t, body, op))
            if l6d_multivm.is_bundle(t):         # its parts' run options come from their families at every start
                for k in ("qemu_options", "qemu_version", "qemu_arch", "qemu_nic"):
                    a.pop(k, None)
        elif typ == "iol":
            eth, nvram, serial = _int(body.get("ethernet")), _int(body.get("nvram")), _int(body.get("serial"))
            a.update(ethernet=eth if eth >= 0 else 2, nvram=nvram if nvram > 0 else 1024, ram=ram,
                     serial=serial if serial >= 0 else 2, console="")
        elif typ == "vpcs":
            a["ethernet"] = 1
        elif typ in l6f_switches.TYPES:                # a built-in switch: its ports, no image, a small share of RAM (brief L6f)
            a.update(l6f_switches.new_node_attrs(typ, body))
        else:
            eth = _int(body.get("ethernet"))
            a.update(ethernet=eth if eth > 0 else 1, ram=ram)
        a.update(delay=delay, icon=icon, config=config,
                 left=left if left >= 0 else random.randint(100, 924), top=top if top >= 0 else random.randint(100, 668))
        out.append(a)
    return out


def twinax_type_node(t, op, cookie):
    """A twinax type with no template of its own (the shipped light types, step 7): it borrows its `base` template's
    defaults (a docker or linux node) and keeps its own id as the node's template, so the resolver finds its type.
    -> (template data, op) or None. Its image must be here: never another image in its place."""
    import devtypes, enginetypes, palette
    nt = enginetypes.STORE.get(t) if devtypes.ID_OK.match(t) else None
    base = str((nt or {}).get("base") or "")
    if not nt or not base or base == t:
        return None
    tpl = template_data(base, cookie)
    if not tpl:
        return None
    if nt.get("node_type") == "qemu" and (nt.get("console") or {}).get("kind") == "serial":      # its own text console, not its base's
        tpl = {**tpl, "options": {**(tpl.get("options") or {}), "console": {"value": "telnet"}}}   # screen, where no check can type (12-21)
    want = str(((nt.get("get") or {}).get("image")) or "")
    images = _listed(((tpl.get("options") or {}).get("image") or {})) or []
    if op.get("image") is None:
        pick = want if want in images else next((i for i in images if want and (i == want or i.startswith(want + "-"))), None)
        if not pick:
            raise Fail(409, f"the image of {nt.get('label') or t} is not on this server yet: get it from its tile first")
        op = {**op, "image": pick}
    lim = nt.get("limits") or {}
    op = {**op, **({"ram": lim["ram"]} if op.get("ram") is None and lim.get("ram") else {}),
          **({"cpu": lim["cpu"]} if op.get("cpu") is None and lim.get("cpu") else {}),
          **({"ethernet": (nt.get("interfaces") or {})["default"]} if op.get("ethernet") is None and (nt.get("interfaces") or {}).get("default") else {}),
          **({"icon": palette.entry(t, nt, True)["icon"]} if op.get("icon") is None else {})}      # the list's picture, not its base's (12-21: every FRR a box)
    return tpl, op


def add_node(lab, op, user, cookie):
    t = str(op.get("template") or "")
    import l6d_multivm                            # a device made of several VMs: twinax's own template, whoever answers the API
    tpl = (l6d_multivm.template_data(t) if l6d_multivm.is_bundle(t) else None) or (template_data(t, cookie) if t else None)
    if t and not tpl:
        got = twinax_type_node(t, op, cookie)
        if got:
            tpl, op = got
            tpl = {**tpl, "_twinax_only": True}
    if not t or not tpl:
        raise Fail(400, f"unknown template {t!r}")
    try:
        tenant = int(user["tenant"])
    except (KeyError, TypeError, ValueError):
        tenant = None
    with lab.lock:
        lab.reload_if_changed()
        now = unl.view(lab.tree)["nodes"]
        nodes = build_nodes(t, tpl, op, set(now), tenant, [n.get("name") for n in now.values()]) if tenant is not None else None
        if nodes is not None:                        # the ids chosen and written under one hold of the lock
            ev, rel = add_built(lab, nodes, user)
    if nodes is not None:
        engine._observe(lab.path, rel)
        return ev
    if tpl.get("_twinax_only"):                         # the template route has none of that name: it could not add it either
        raise Fail(400, f"{t} could not be added: its node could not be made from its base template")
    logging.warning("add_node: template %r (type %r) not built by twinax, asking the template route", t, tpl.get("type"))
    return add_node_eve(lab, op, user, cookie, t, tpl)


def add_built(lab, nodes, user):
    """Whole nodes (their attributes, ids chosen and free) into the lab, as one change every open page reloads for: the
    template route's add and a declared lab's new devices (declare.py). Called holding lab.lock, the ids chosen under that
    same hold; -> (event, rel): engine._observe(lab.path, rel) once the lock is let go."""
    with lab.lock:
        lab_id = lab.tree.getroot().get("id")
        for nd in nodes:
            number_given(lab_id, nd.get("id"))
        ev = lab.apply({"op": "add_node", "nodes": nodes}, user["username"])
        lab.flush()                              # the template route reads the file for configs and start
        lab.version += 1                         # the client treats add_node as "reload": tell it to resync
        rel = {"v": lab.version, "reload": True, "at": int(time.time() * 1000)}
        lab.history.append(rel)
        engine._deliver(lab.path, rel)           # under the lock: in version order for the pages (audit M-30)
    return ev, rel


def add_node_eve(lab, op, user, cookie, t, tpl):
    body = {k: v.get("value") for k, v in (tpl.get("options") or {}).items()}
    body.update(template=t, type=tpl.get("type"), count=int(op.get("count") or 1), postfix=0,
                left=int(op.get("left") or 0), top=int(op.get("top") or 0))
    if op.get("name"):
        body["name"] = str(op["name"])
    for k in ("image", "icon", "ram", "cpu", "ethernet"):
        if op.get(k) is not None:
            body[k] = op[k]
    lab.flush()
    now = unl.view(lab.tree)["nodes"]
    if not op.get("name") and body["count"] == 1:
        body["name"] = new_names(body.get("name"), [n.get("name") for n in now.values()], 1)[0]
    before = set(now)
    r = core.eve(f"/api/labs{need_lab(user)}/nodes", cookie, "POST", body)
    if r.get("status") != "success":
        raise Fail(400, "the device could not be added: " + str(r.get("message")))
    lab.reload_if_changed()
    ids = sorted(set(unl.view(lab.tree)["nodes"]) - before)
    return lab.emit({"op": "add_node", "ids": ids}, user["username"])


def duplicate(lab, op, user, cookie):
    """A copy of a node: same template, image and resources, its startup config, placed beside it."""
    src = unl.view(lab.tree)["nodes"].get(int(op.get("node") or 0))
    if not src:
        raise Fail(400, "no such node")
    names = {n["name"] for n in unl.view(lab.tree)["nodes"].values()}
    name, i = f"{src['name']}-copy", 2
    while name in names:
        name, i = f"{src['name']}-copy{i}", i + 1
    extra = {k: src[k] for k in ("image", "icon", "ram", "cpu", "ethernet") if src.get(k) not in (None, "")}
    ev = add_node(lab, {"template": src["template"], "name": name, "left": int(src.get("left", 0)) + 60, "top": int(src.get("top", 0)) + 60, **extra}, user, cookie)
    keep = {k: src[k] for k in l6f_switches.ATTRS if k != "ethernet" and src.get(k) not in (None, "")} \
        if l6f_switches.is_builtin(src) else {}                  # the port count came with `extra` (and FR/ATM have none)
    # what the add does not take: the device's own settings, never what is one device's alone (its MAC, its machine UUID and
    # the licence made for that UUID)
    own = {k: src[k] for k in ("serial", "nvram", "idlepc", "console", "delay", "qemu_arch", "qemu_nic", "qemu_options", "management_address", "timos_line")
           if src.get(k) not in (None, "")}
    slots = {}
    if src.get("type") == "dynamips":
        import decc_routes
        slots = decc_routes.current(unl._get(unl._nodes(lab.tree.getroot()), "node", src["id"], "node"))
    for nid in ev["op"]["ids"]:
        if keep:                                     # a built-in switch's copy keeps its VLANs, PVCs or connections
            lab.apply({"op": "set_switch", "id": nid, "attrs": keep}, user["username"])
        if own:
            try:
                lab.apply({"op": "set_node", "id": nid, "attrs": own}, user["username"])
            except unl.OpError as e:                 # a value of an imported lab this version refuses: the copy stays, with its type's own
                logging.warning("duplicate: the settings of %s were not copied: %s", src["name"], e)
        if slots:
            lab.apply({"op": "set_slots", "id": nid, "slots": {str(k): m for k, m in slots.items()}}, user["username"])
    labname = need_lab(user)
    cfg = (core.eve(f"/api/labs{labname}/configs/{src['id']}", cookie).get("data") or {}).get("data")
    import day0files
    for nid in ev["op"]["ids"]:
        if cfg:                                      # booted from by the copy when the original boots from it (Duet A-305)
            core.eve(f"/api/labs{labname}/configs/{nid}", cookie, "PUT", {"data": cfg, "boot": str(src.get("config")) == "1"})
        day0files.store().copy_node(lab.tree.getroot().get("id"), src["id"], nid)
    return ev


RUNTIME.update(start=power("start", "running"), stop=power("stop", "stopped"), wipe=power("wipe", "wiped"),
               reload=power("reload", "running"), add_node=add_node, duplicate=duplicate)


# ------------------------------------------------------------------ REST
def full_snapshot(lab, user):
    """The engine's snapshot plus what only the runtime knows: which nodes are running, and who asks."""
    out = {**lab.snapshot(), "running": sorted(remote_running(lab)), "me": user["username"],
           "lab_path": need_lab(user), "unavailable": {str(n): why for n, why in remote_unavailable(lab).items()},
           **placement_view(lab)}
    try:
        out["serial_late"] = {str(n): p for n, p in serial_late(lab).items()}
    except Exception:
        logging.exception("serial cables that wait for a start not read")
    try:                                               # the lab's details (lock, author, ...): the app's copy, kept by set_meta events
        with getattr(lab, "lock", None) or contextlib.nullcontext():
            out["lab"]["meta"] = l6f_labmeta.public(lab.tree)
    except Exception:
        logging.exception("lab details not added to the snapshot")
    try:                                               # the same lab in the engine API's objects (nodes with states, links, machines):
        import enginev1                                # what readers move to; the keys above stay until the last one has moved
        out["engine"] = enginev1.lab_read(lab, {**user, "lab": need_lab(user)})
    except Exception:
        logging.exception("engine objects not added to the snapshot")
    return out


def placement_view(lab):
    """Where devices run ({node: {id, name, pinned}}): only when machines have been added (a single machine adds nothing)."""
    cl = _cluster()
    where = cl.CTL.where(lab.tree.getroot().get("id")) if cl else None
    if where is None:
        return {}
    return {"placement": where}


def r_live(c):
    return full_snapshot(engine.get(lab_file(c.user)), c.user)


def r_op(c):
    body = c.body if isinstance(c.body, dict) else {}        # a JSON list or string: "op missing", never a 500
    return do_op(lab_file(c.user), body.get("op"), c.user, c.cookie)


# ------------------------------------------------------------------ WebSocket
class Client:
    """One open lab page. What it is sent is queued for its own sender thread (audit M-30, L-14): a viewer whose socket is
    full (a sleeping laptop) never blocks a lab verb, another viewer or a member's report; it is cut off and catches up."""
    def __init__(self, sock, user, cookie, path):
        from term import Sender                      # here: the unit tests that never open a page give live a stand-in term
        self.sock, self.user, self.cookie, self.path = sock, user, cookie, path
        self.tx = Sender(sock, name="twinax-ws-lab")

    @property
    def alive(self):
        return self.tx.alive

    def send(self, obj):
        self.tx.put(lambda: json.dumps(obj, separators=(",", ":")).encode(), 1)

    def on_event(self, ev):
        if ev.get("gone"):
            self.send({"type": "gone"})
        elif ev.get("reload"):
            self.send({"type": "reload", "v": ev["v"]})
        else:
            self.send({"type": "event", **ev})


def presence(path):
    with clients_lock:
        cs = list(clients.get(path, ()))
    users = sorted({c.user["username"] for c in cs if c.alive})
    for c in cs:
        c.send({"type": "presence", "users": users})


def relay_select(path, src, sel):
    with clients_lock:
        others = [c for c in clients.get(path, ()) if c is not src and c.alive]
    for c in others:
        c.send({"type": "select", "user": src.user["username"], "client": id(src), "sel": sel})


def drag_items(items):
    """The live positions of a drag, checked: at most 500 items, each a node or network id with whole coordinates."""
    out = []
    for it in (items if isinstance(items, list) else [])[:500]:
        try:
            if it.get("kind") in ("node", "network"):
                out.append({"kind": it["kind"], "id": int(it["id"]), "left": int(round(float(it["left"]))), "top": int(round(float(it["top"])))})
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return out


def relay_drag(path, src, items):
    """Where the items are while a user drags them (10 a second), for the others to draw: never applied or saved. The drop
    is the one op (applying each live step reloaded the lab for everyone and wrote the lab file 10 times a second)."""
    with clients_lock:
        others = [c for c in clients.get(path, ()) if c is not src and c.alive]
    for c in others:
        c.send({"type": "drag", "client": id(src), "user": src.user["username"], "items": items})


def r_ws(c):
    path = lab_file(c.user)
    lab = engine.get(path)
    ws_handshake(c.handler)
    sock = c.handler.connection
    sock.settimeout(None)
    with contextlib.suppress(OSError):               # an https page's is a local pair's end (webfront._unwrapped), its TLS socket has it
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # small frames back to back: no 40 ms Nagle wait
    cl = Client(sock, c.user, c.cookie, path)
    try:
        v = int(c.q.get("v", -1))
    except ValueError:
        v = -1
    cl.send({"type": "hello", "me": c.user["username"], "role": c.user.get("role"), "boot": lab.run})
    with lab.lock:                                   # catch-up and subscribe atomically: no event slips between
        missed = lab.events_since(v, c.q.get("run") or None)
        if missed is None:
            cl.send({"type": "snapshot", **full_snapshot(lab, c.user)})
        else:
            for ev in missed:
                cl.on_event(ev)
        engine.subscribe(path, cl.on_event)
    with clients_lock:
        clients.setdefault(path, set()).add(cl)
    presence(path)
    try:
        while cl.alive:
            opcode, data = ws_recv(sock)
            if opcode == 8:
                break
            if opcode == 9:
                cl.tx.put(data, 10)
                continue
            if opcode != 1:
                continue
            try:
                msg = json.loads(data)
            except ValueError:
                continue
            if not isinstance(msg, dict):                # a frame of JSON that is not an object: ignored like one that is not JSON
                continue
            kind = msg.get("type")
            if kind == "ping":
                cl.send({"type": "pong", "at": int(time.time() * 1000)})
            elif kind == "select":                       # show the others what this user has selected
                sel = [str(x)[:40] for x in (msg.get("sel") or [])][:50]
                relay_select(path, cl, sel)
            elif kind == "drag":                         # live positions of a drag: shown to the others, not applied
                if c.user.get("role") != "user":         # who may move things (can_edit)
                    relay_drag(path, cl, drag_items(msg.get("items")))
            elif kind == "op":
                cid = msg.get("cid")
                try:
                    ev = do_op(path, msg.get("op"), c.user, c.cookie)
                    cl.send({"type": "ack", "cid": cid, "v": ev.get("v"), "data": ev})
                except Fail as e:
                    cl.send({"type": "error", "cid": cid, "code": e.code, "message": e.msg})
                except Exception as e:                                   # never kill the socket on one bad op
                    cl.send({"type": "error", "cid": cid, "code": 500, "message": core.server_error(e)})
    except (ConnectionError, OSError, ValueError):
        pass
    finally:
        cl.tx.kill()
        engine.unsubscribe(path, cl.on_event)
        with clients_lock:
            clients.get(path, set()).discard(cl)
        relay_select(path, cl, [])
        presence(path)
    return core.SENT


def r_ifaces(c):
    """Every interface of a node (connected or not), id -> name; the link tool's port menu."""
    try:
        nid = int(c.q.get("node"))
    except (TypeError, ValueError):
        raise Fail(400, "node is required")
    names = iface_names(engine.get(lab_file(c.user)), nid, c.user, c.cookie)
    return {str(k): v for k, v in sorted(names.items())}


def r_devices(c):
    """Node templates that have an image installed, with the device-list category and icon."""
    import palette, store
    listed = (core.eve("/api/list/templates/", c.cookie) or {}).get("data") or {}
    custom = {t["name"] for t in store.custom_list()}
    info = store.templates()
    out = []
    for key, label in listed.items():
        if str(label).endswith(".missing"):
            continue
        i = info.get(key.lower(), {})
        out.append({"template": key, "name": str(label), "type": i.get("type") or "qemu", "icon": i.get("icon") or "",
                    "category": store.category_of(i), "custom": key in custom,
                    "note": palette.note_of(key, info)})
    have = {d["template"] for d in out}
    out += [d for d in l6f_switches.device_rows() if d["template"] not in have]    # built in: nothing to download (brief L6f)
    return sorted(out, key=lambda d: d["name"].lower())


_traffic = {}                  # port key -> (time, packets the device sent, packets it received): one baseline per port
_traffic_last = {}             # port key -> the last rates computed for it: (sent/s, received/s)
TRAFFIC_MIN_S = 1.0            # a read sooner than this after the port's last one answers that one's rates (review 12-02:
                               # two viewers of one lab each measured against the other's read a moment before, and the
                               # canvas's direction flipped with every poll)


def _rate(key, now, sent, received):
    """Packets per second sent and received by one port since its last sample -> (sent/s, received/s), or None on a first
    one. `now`: when the counters were taken (a member's: its report's time)."""
    prev = _traffic.get(key)
    if prev and 0 <= now - prev[0] < TRAFFIC_MIN_S:
        return _traffic_last.get(key)
    _traffic[key] = (now, sent, received)
    if not prev or now <= prev[0]:
        return None
    dt = now - prev[0]
    r = (max(0, sent - prev[1]) / dt, max(0, received - prev[2]) / dt)
    _traffic_last[key] = r
    return r


def _net_dev():
    """{interface: {"tx": what the device sent, "rx": what it was sent}} for every interface here, from ONE read of
    /proc/net/dev (as the engine's link counters, enginev1.link_facts): one read per poll, whatever the lab's size."""
    import linkend
    try:
        with open("/proc/net/dev") as f:
            return linkend.proc_net_dev(f.read())
    except OSError:
        return {}


def traffic_ports(view, tenant, lab_id, now, stats=None, remote=None, unit_here=None):
    """[(node, port, key, sample time, (sent, received))] of every port whose counters can be read now, whichever machine
    runs the device (review 12-02). All counters in the device's view. A local port: from one /proc/net/dev read, at
    `now`; the agent's lab-bound tap name needs no check, its older name one unit check per node. A member's port: its last
    report, at that report's time (reports come every few seconds: a poll in between answers the last rates, never a zero)."""
    stats = _net_dev() if stats is None else stats
    remote = _remote_rows(lab_id) if remote is None else remote
    unit_here = unit_here or (lambda lab, node: core.twinax_unit_here(lab, node))
    out = []
    for nid, n in view["nodes"].items():
        mine = {}                                         # per node: does this lab run it here (asked once per node)
        def once(what, ask):
            if what not in mine:
                mine[what] = bool(ask())
            return mine[what]
        for ifid in n.get("interfaces", {}):
            got, at = None, now
            if lab_id:
                names = core.twinax_taps(lab_id, nid, ifid)
                if names and names[0] in stats:
                    dev, got = names[0], stats[names[0]]
                elif len(names) > 1 and names[-1] in stats and once("twinax", lambda: unit_here(lab_id, nid)):
                    dev, got = names[-1], stats[names[-1]]
            if got is None:
                row = remote.get(str(nid)) or {}
                got = (row.get("counters") or {}).get(str(ifid))
                dev, at = f"m:{lab_id}:{nid}:{ifid}", row.get("at")
                if not isinstance(got, dict) or not isinstance(at, (int, float)):
                    continue
            out.append((nid, ifid, dev, at, (int((got.get("tx") or {}).get("packets") or 0), int((got.get("rx") or {}).get("packets") or 0))))
    return out


def _remote_rows(lab_id):
    """{node: the row its member last reported, with the report's time `at`} for this lab's devices running on members
    that answer (cluster CTL.traffic_rows); {} on a single machine."""
    cl = _cluster()
    if not cl or not lab_id:
        return {}
    try:
        return cl.CTL.traffic_rows(lab_id)
    except Exception:
        logging.exception("member counters not read")
        return {}


def r_traffic(c):
    """Packets per second on every port of the lab's running devices, whichever builder and machine runs them.
    ?dir=1 (the canvas's traffic effect): {"out": sent by the device, "in": received} per port instead of their sum."""
    lab = engine.get(lab_file(c.user))
    tenant = int(c.user["tenant"])
    split = str(c.q.get("dir") or "") == "1"
    out, now = {}, time.time()
    for nid, ifid, key, at, (sent, received) in traffic_ports(unl.view(lab.tree), tenant, lab.tree.getroot().get("id"), now):
        r = _rate(key, at, sent, received)
        if r is not None:
            out[f"{nid}:{ifid}"] = {"out": round(r[0], 1), "in": round(r[1], 1)} if split else round(r[0] + r[1], 1)
    return out


def r_icons(c):
    """Every device icon twinax offers: its own sets (Affinity, IBM Carbon, Red Hat) and
    the ones uploaded in the Image store."""
    import webfront                                  # the folders the web front serves /images/icons/ from, in its order:
    seen = set()                                     # twinax's own (install.sh puts the symbols there), then the legacy one while it is
    for root in webfront.Config().images:            # there (second review 12-06, item 2)
        try:
            seen |= {f for f in os.listdir(os.path.join(root, "icons"))
                     if f.startswith(("twinax-affinity-", "gns3-affinity-", "twinax-carbon-", "twinax-redhat-")) and f.lower().endswith(".svg")}
        except OSError:
            continue
    out = sorted(seen)
    mine = os.path.join(core.DATA, "icons")           # uploaded in the Image store, served as images/icons/uploaded/
    if os.path.isdir(mine):
        out += sorted("uploaded/" + f for f in os.listdir(mine) if f.lower().endswith((".png", ".svg")))
        for pack in sorted(os.listdir(mine)):                         # icon packs: uploaded/<pack>/<file>
            if os.path.isdir(os.path.join(mine, pack)):
                out += sorted(f"uploaded/{pack}/{f}" for f in os.listdir(os.path.join(mine, pack)) if f.lower().endswith((".png", ".svg")))
    return out


EXTRA_ROUTES[("GET", "/icons")] = r_icons


def r_host_networks(c):
    """The host networks this machine has (pnet bridges, what is behind each), labelled for people (F42); without the legacy
    bridges, the ten Cloud ids named after the automatic cloud each is here (lane L8)."""
    import hostnets
    return hostnets.picker(nat_if=core.NAT_IF, table=hostnets.legacy_table(os.path.join(core.DATA, "engine", "clouds.json")),
                           nat_on=bool(core.settings.get("natcloud")))


EXTRA_ROUTES[("GET", "/host/networks")] = r_host_networks
EXTRA_ROUTES[("GET", "/lab/traffic")] = r_traffic
EXTRA_ROUTES[("GET", "/devices")] = r_devices
EXTRA_ROUTES[("GET", "/lab/ifaces")] = r_ifaces
EXTRA_ROUTES[("GET", "/lab/live")] = r_live
EXTRA_ROUTES[("POST", "/lab/op")] = r_op
EXTRA_ROUTES[("GET", "/ws")] = r_ws


# ---------------------------------------------------------------- shared running labs (one running copy per lab)
# A running lab lives in the pod of whoever started it. Opening a lab that already runs in someone else's pod joins that
# pod (same devices and consoles) without touching what the owner has open; opening any other lab returns the user to
# their own pod. accounts.pod_of reads the map at sign-in.
import json as _json
SHARE = core.DATA + "/shared_pods.json"
_share_lock = threading.Lock()


def _share_load():
    try:
        return _json.load(open(SHARE))
    except (OSError, ValueError):
        return {}


def _share_save(m):
    with open(SHARE + ".tmp", "w") as f:
        _json.dump(m, f)
    os.chmod(SHARE + ".tmp", 0o644)
    os.replace(SHARE + ".tmp", SHARE)


def own_pod(username):
    row = core.sql(f"select id from pods where username='{username}'") if re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", username) else []
    return int(row[0][0]) if row else None


def running_pod_of(lab_id):
    """The pod (tenant) where this lab's devices run, on every builder and machine, or None."""
    for r in core.running_rows():
        if r["lab_id"] == lab_id and r["tenant"] is not None:
            return int(r["tenant"])
    return None


def pod_owner(pod):
    row = core.sql(f"select username from pods where id={int(pod)}")
    return row[0][0] if row else None


def r_lab_open(c):
    lab = labpath.address(str(c.body.get("lab") or ""))
    path = os.path.normpath(core.LABS + lab)
    if not lab.startswith("/") or not path.startswith(core.LABS + "/") or not labpath.is_lab(path):
        raise Fail(404, f"lab {lab} not found")
    lab = path[len(core.LABS):]                               # the normalised name, used for the check, the map and the API
    try:                                                      # the folder lock, before the lab is looked at or joined (batch 2
        import policy                                         # review: the body's lab never went through the dispatcher)
        ok, why = policy.folder_ok(c.user.get("username", ""), c.user.get("folder") or "/", lab)
    except ImportError:
        ok = True
    if not ok:
        raise Fail(403, why)
    if lab.startswith("/Trash/"):                             # opened there, the next "Empty trash" took it with its running devices
        raise Fail(409, "This lab is in the Trash. Restore it first, then open it.")      # (final audit, Duet C-216)
    if not os.path.exists(path):
        why = labconvert.left(core.LABS + labpath.api(lab))     # it is there, in the older format, and could not be carried over
        raise Fail(409 if why else 404, f"lab {labpath.name(lab)} cannot be opened: {why}" if why else f"lab {lab} not found")
    me, mine = c.user["username"], own_pod(c.user["username"])
    lab_id = engine.get(path).tree.getroot().get("id")
    pod = running_pod_of(lab_id)
    with _share_lock:
        m = _share_load()
        if isinstance(m.get(me), int):                        # an admin pinned this user to a pod: plain open there
            pod = None
        elif pod is not None and pod != mine:                 # running in someone else's pod: join it
            m[me] = {"pod": pod, "lab": lab}
            _share_save(m)
            return {"lab": lab, "joined": pod_owner(pod)}
        elif m.pop(me, None) is not None:                     # only a change is written: a full disk never keeps a lab shut
            _share_save(m)
    r = core.eve(f"/api/labs{lab}/topology", c.cookie)      # records the open lab on the user's own pod
    if r.get("status") not in (None, "success") and r.get("code") not in (None, 200):
        raise Fail(400, r.get("message") or "the lab could not be opened")
    return {"lab": lab, "joined": None}


def r_lab_close(c):
    me = c.user["username"]
    with _share_lock:
        m = _share_load()
        if isinstance(m.get(me), dict):                       # leaving a joined lab: the owner's pod is not touched
            m.pop(me)
            _share_save(m)
            return {"closed": True}
    r = core.eve("/api/labs/close", c.cookie, method="DELETE")
    if isinstance(r, dict) and str(r.get("code")) == "403":     # refused (a lock): never answered "closed" (batch 4 review)
        raise Fail(403, r.get("message") or "the lab could not be closed")
    return {"closed": True}


EXTRA_ROUTES[("POST", "/lab/open")] = r_lab_open
EXTRA_ROUTES[("POST", "/lab/close")] = r_lab_close

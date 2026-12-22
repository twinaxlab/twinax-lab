"""twinax's own routes for brief L6f (lab details, pictures and maps, what the machines can offer) and the runtime side of
its two ops. Loaded by twinax.py with the other feature modules; everything it changes goes through live.do_op, so the
role, the folder lock, the lab's own lock and every open editor are dealt with as for any other edit.

  GET  /lab/details            the open lab's details (author, description, version, body, script timeout, lock)
  GET  /lab/pictures           its pictures (no bytes) with their areas read out
  GET  /lab/picture?id=N       one picture's bytes, with its own media type
  POST /lab/pictures           {name, data (base64)}: a new picture (the add_picture op)
  GET  /lab/l6f/caps           {"ovs": an Open vSwitch network can be placed somewhere, "switches": the built-in switches can}
  GET  /lab/serials?node=N     a device's serial ports, id -> name (the cable tool's port picker shows them beside /lab/ifaces)
"""
import base64, binascii, logging, shutil, subprocess

import core
import engine
import live
import l6f_labmeta
import l6f_ovs
import l6f_picmaps
import l6f_switches
import labstore
from core import Fail

log = logging.getLogger("twinax.l6f")


def _lab(c):
    return engine.get(live.lab_file(c.user))


def r_details(c):
    lab = _lab(c)
    with lab.lock:
        return l6f_labmeta.public(lab.tree)


def r_pictures(c):
    lab = _lab(c)
    with lab.lock:
        pics = labstore.Lab(lab.tree).pictures()
    return l6f_picmaps.listing(pics)


def r_picture(c):
    lab = _lab(c)
    try:
        pid = int(c.q.get("id"))
    except (TypeError, ValueError):
        raise Fail(400, "id must be a picture number")
    with lab.lock:
        p = labstore.Lab(lab.tree).pictures().get(pid)
    if not p:
        raise Fail(404, f"no picture {pid}")
    try:
        data = base64.b64decode("".join(str(p.get("data") or "").split()))
        kind = l6f_picmaps.image_info(data)[0]
    except (binascii.Error, ValueError):
        raise Fail(415, "this picture's data is not an image twinax can show")
    c.handler.reply(200, raw=data, ctype=kind, extra={"X-Content-Type-Options": "nosniff"})
    return core.SENT


def r_add_picture(c):
    body = c.body if isinstance(c.body, dict) else {}
    op = {"op": "add_picture", "name": body.get("name"), "data": body.get("data")}
    if body.get("areas") is not None:
        op["areas"] = body["areas"]
    return live.do_op(live.lab_file(c.user), op, c.user, c.cookie)


def _local_ovs():
    if not shutil.which("ovs-vsctl"):
        return False
    try:
        return subprocess.run(["ovs-vsctl", "--timeout=3", "show"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def r_caps(c):
    cl = live._cluster()
    members = []
    if cl is not None:
        try:
            members = [m for m in cl.CTL.pool_members() if m.get("state") in getattr(cl, "USABLE", ("healthy", "degraded"))
                       or m.get("id") == "master"]
        except Exception:
            log.exception("machines not read for the network types on offer")
    ovs = l6f_ovs.offered(members) if members else _local_ovs()
    return {"ovs": bool(ovs), "switches": any(((m.get("caps") or {}).get("swnodes")) for m in members) if members else True}


def serial_names(node, ask=None):
    """{interface id: name} of a device's serial ports: IOL's serial groups (s<group>/<unit>, after its Ethernet groups, the
    ids IOL itself uses), the FR and ATM switches' ports, and for any other type what the lab API answers (`ask()`)."""
    typ = str(node.get("type") or "")
    if typ in l6f_switches.SERIAL:
        return l6f_switches.iface_names(node)
    if typ in l6f_switches.ETHERNET:
        return {}
    if typ == "iol":
        eth, ser = l6f_switches._int(node.get("ethernet"), 0), l6f_switches._int(node.get("serial"), 0)
        return {x + eth + y * 16: f"s{x + eth}/{y}" for x in range(max(0, ser)) for y in range(4)}
    try:
        got = (ask() if ask else {}) or {}
    except Exception:
        return {}
    items = got.items() if isinstance(got, dict) else enumerate(got)
    return {int(k): str((v or {}).get("name") or k) for k, v in items if str(k).isdigit()}


def r_serials(c):
    try:
        nid = int(c.q.get("node"))
    except (TypeError, ValueError):
        raise Fail(400, "node is required")
    lab = _lab(c)
    node = live.unl.view(lab.tree)["nodes"].get(nid)
    if not node:
        raise Fail(400, f"no device {nid}")
    ask = lambda: ((core.eve(f"/api/labs{core.need_lab(c.user)}/nodes/{nid}/interfaces", c.cookie) or {}).get("data") or {}).get("serial")
    return {str(k): v for k, v in sorted(serial_names(node, ask).items())}


# ---------------------------------------------------------------- the runtime side of set_switch and set_network
def _running(lab, user):
    return live.remote_running(lab)


def set_switch(lab, op, user, cookie):
    """A built-in switch's settings. The Ethernet switch takes a change while it runs (its ports are refreshed as after a
    cable change); the FR and ATM switches, whose tables live in their process, are changed while stopped."""
    try:
        nid = int(op.get("id"))
    except (TypeError, ValueError):
        raise Fail(400, "id must be a node number")
    node = live.unl.view(lab.tree)["nodes"].get(nid) or {}
    up = nid in _running(lab, user)
    what = 'PVCs' if node.get('type') == 'frswitch' else 'connections'
    if up and node.get("type") in l6f_switches.SERIAL:
        raise Fail(409, f"stop {node.get('name') or 'the switch'} to change its {what} or ports")
    attrs = op.get("attrs") or {}
    if "ethernet" in attrs and str(attrs["ethernet"]).strip() != str(node.get("ethernet") or "") and \
            (up or live._starting_now(lab, nid)):              # the port count is hardware, as set_node's (LOCKED_WHILE_RUNNING)
        raise Fail(409, f"stop {node.get('name') or 'the switch'} to change its number of ports")
    if not up and node.get("type") in l6f_switches.SERIAL and live._starting_now(lab, nid):     # review of C10, item 4
        raise Fail(409, f"{node.get('name') or 'the switch'} is starting: change its {what} or ports once it runs, after a stop")
    try:
        ev = lab.apply(op, user["username"])
    except live.unl.OpError as err:
        raise Fail(err.code, err.msg)
    if up:
        live.refresh_cluster(lab, user["tenant"], cookie)       # its ports carry their VLANs: the agent sets them in place
    return ev


def set_network(lab, op, user, cookie):
    try:
        ev = lab.apply(op, user["username"])
    except live.unl.OpError as err:
        raise Fail(err.code, err.msg)
    if set(op.get("attrs") or {}) & set(l6f_ovs.SETTINGS):
        live.refresh_cluster(lab, user["tenant"], cookie)       # the bridge's settings ride on its ports: set in place
    return ev


live.RUNTIME.update(set_switch=set_switch, set_network=set_network)
core.EXTRA_ROUTES[("GET", "/lab/details")] = r_details
core.EXTRA_ROUTES[("GET", "/lab/pictures")] = r_pictures
core.EXTRA_ROUTES[("GET", "/lab/picture")] = r_picture
core.EXTRA_ROUTES[("POST", "/lab/pictures")] = r_add_picture
core.EXTRA_ROUTES[("GET", "/lab/l6f/caps")] = r_caps
core.EXTRA_ROUTES[("GET", "/lab/serials")] = r_serials

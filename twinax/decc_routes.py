"""twinax lab's own routes for brief DEC-C (the app side of three integration decisions). Loaded by twinax.py with the
other feature modules.

Dynamips modules (lane L6a2: a definition's `slot_modules`, a WIC bay n kept as slot 8 + n):
  GET  /lab/decc/slots?node=N     {node, template, bays: [{slot, name, module, offered: [{module, ports, kind, kept?}]}]}
  op   set_slots {id, slots: {"<slot>": module | ""}}    a lab edit like any other (live.do_op: role, lab lock; the engine:
                                  versioned, pushed to every page, saved, undone); refused while the router runs, for a bay
                                  or module its definition does not list, and for a bay with a cable on one of its ports
  Dynamips' own driver table marks four modules "NOT WORKING" (UNPROVEN). They stay where a lab already has them (an
  imported lab keeps its router as it was) and are never offered for a router that does not have them, until a live boot
  shows IOS uses them: the lead then names them in PROVEN.

Part consoles of a device made of several VMs (lane L6d: vMX, vQFX, SR OS):
  GET  /lab/decc/parts            {"<node>": [{name, label, control}]}, the control part first, for every such device
  GET  /term/part?node=N&part=P&ticket=T    (WebSocket) the part's own serial console (`parts/console-<part>.sock` in
                                  the device's folder), with the terminal's one-time ticket and Origin check; on this
                                  server directly, on a member through its agent (POST /display, what = "part:<name>")
  The control part's console is the device's own console (the terminal's route, recorded as every console).

Console logins (lane L6c: `access: node_settings`, the login comes from the device's settings):
  GET  /configs/decc/logins       {"<node>": {asks, factory_user, user, has_password, has_config}} for every device whose
                                  family types into its console with a login; `user` is the saved one, else the vendor's
                                  public factory user name. A password is never sent back
  POST /configs/decc/login        {node, user, password}: kept with the lab's other device settings (auto.py's file, 0600).
                                  A password is required the first time; an empty one later keeps the saved one
"""
import json, logging, os, re, socket, sys

import core

log = logging.getLogger("twinax.decc")

# ---------------------------------------------------------------- Dynamips modules
WIC_SLOT = 8
UNPROVEN = ("C7200-IO-2FE", "C7200-IO-GE-E", "PA-2FE-TX", "PA-GE")   # Dynamips' driver table: supported = 0 ("NOT WORKING")
PROVEN = frozenset()          # the lead's flag: a module of UNPROVEN named here after a live boot is offered to every router
PORTS_PER_SLOT = 16           # interface id = 16 * slot + port (the lab file's rule for every Dynamips port)
_SLOT_ATTR = re.compile(r"slot\d+")


def _definition(template, get=None):
    try:
        if get is None:
            import devdefs
            get = devdefs.get
        return get(str(template or ""), "GenuineIntel") or {}
    except Exception:                       # no such family, a definition that cannot be read: no bays, never a crash
        log.exception("definition of %r not read", template)
        return {}


def bay_modules(template, get=None):
    """{slot: [module, ...]} of a Dynamips family, as its definition's `slot_modules` lists them ("" = the bay may be empty)."""
    sm = _definition(template, get).get("slot_modules") or {}
    out = {}
    for k, mods in (sm.items() if isinstance(sm, dict) else []):
        if str(k).isdigit() and isinstance(mods, dict):
            out[int(k)] = [str(m) for m in mods]
    return dict(sorted(out.items()))


def bay_name(slot):
    """A bay as the user knows it: "Slot 1", or "WIC bay 0" for slot 8."""
    return f"WIC bay {int(slot) - WIC_SLOT}" if int(slot) >= WIC_SLOT else f"Slot {int(slot)}"


def current(node_el):
    """{slot: module} of a router in the lab file, the one reading rule (live.dyn_view starts the router by it too):
    slot<N> attributes, then the <slot> elements written over them bay by bay, so a file mixing both spellings
    loses no bay (audit 12-08, M195); an empty one is left out."""
    kept = [(k[4:], v) for k, v in node_el.attrib.items() if _SLOT_ATTR.fullmatch(k)] + \
           [(s.get("id"), s.get("module")) for s in node_el.findall("slot")]
    out = {}
    for i, m in kept:
        if str(i or "").isdigit():
            out[int(i)] = m
    return {i: m for i, m in out.items() if m}


def _module_info(m):
    try:
        from eveapi import ifnames
        ports, kind = ifnames.MODULES[m][1], ifnames.MODULES[m][2]
    except (ImportError, KeyError, IndexError):
        ports, kind = 0, ""
    return {"module": m, "ports": int(ports), "kind": kind}


def offered(mods, here):
    """What a bay offers: its definition's list, less the modules Dynamips marks not working unless the router already has
    that one there (kept as it is) or the lead has proven it."""
    return [m for m in mods if m not in UNPROVEN or m in PROVEN or m == here]


def bays(template, slots, get=None):
    """Every bay of a router of `template` holding `slots` ({slot: module}): what it holds and what it offers. A bay whose
    list has no "" always holds a module: its first one when the lab names none (the 7200's I/O card)."""
    out = []
    for slot, mods in bay_modules(template, get).items():
        here = slots.get(slot) or ("" if "" in mods else (mods[0] if mods else ""))
        rows = []
        for m in offered(mods, here):
            row = _module_info(m) if m else {"module": "", "ports": 0, "kind": ""}
            if m in UNPROVEN and m not in PROVEN:
                row["kept"] = True          # shown only because this router already has it
            rows.append(row)
        out.append({"slot": slot, "name": bay_name(slot), "module": here, "offered": rows})
    return out


def _err(code, msg):
    import unl
    return unl.OpError(code, msg)


def _cabled(node_el, slot):
    """The names of the router's ports in `slot` that have a cable (the lab file keeps an <interface> only for those)."""
    lo, hi = PORTS_PER_SLOT * slot, PORTS_PER_SLOT * (slot + 1)
    out = []
    for i in node_el.findall("interface"):
        if str(i.get("id") or "").isdigit() and lo <= int(i.get("id")) < hi and \
                ((i.get("network_id") not in (None, "", "0")) or (i.get("remote_id") not in (None, "", "0"))):
            out.append(i.get("name") or i.get("id"))
    return out


def _write(node_el, slots):
    """The router's modules as <slot id module> elements (what every reader reads first); slot<N>
    attributes go, so a bay can never come back from an older spelling once its element is removed."""
    at = None
    for i, child in enumerate(list(node_el)):
        if child.tag == "slot":
            at = i if at is None else at
            node_el.remove(child)
    for k in [k for k in node_el.attrib if _SLOT_ATTR.fullmatch(k)]:
        del node_el.attrib[k]
    if at is None:
        kids = list(node_el)
        at = next((i for i, c in enumerate(kids) if c.tag == "interface"), len(kids))
    import xml.etree.ElementTree as ET
    for n, (slot, m) in enumerate(sorted(slots.items())):
        e = ET.Element("slot", {"id": str(slot), "module": m})
        node_el.insert(at + n, e)


def apply_slots(root, op, prev=None, get=None):
    """The lab edit `{"op": "set_slots", "id": node, "slots": {"<slot>": module | ""}}` on a lab's tree. Checked whole
    before anything changes; `prev["slots"]` gets what each named bay held ("" = empty), so an undo is the same edit."""
    import unl
    e = unl._get(unl._nodes(root), "node", op.get("id"), "node")
    name = e.get("name") or f"device {e.get('id')}"
    if e.get("type") != "dynamips":
        raise _err(400, f"{name} is not a Dynamips router: it has no module bays")
    want = op.get("slots")
    if not isinstance(want, dict) or not want:
        raise _err(400, "set_slots: slots must name at least one bay")
    lists, have = bay_modules(e.get("template"), get), current(e)
    new, was, norm = dict(have), {}, {}
    for k, m in want.items():
        if not str(k).isdigit():
            raise _err(400, f"set_slots: {k!r} is not a bay")
        slot, m = int(k), "" if m is None else str(m)
        if slot not in lists:
            raise _err(400, f"{name} has no {bay_name(slot).lower()}")
        mods = lists[slot]
        default = "" if "" in mods else (mods[0] if mods else "")
        held = have.get(slot) or default
        m = m or default
        if m not in mods:
            raise _err(400, f"{bay_name(slot)} of {name} does not take {m or 'nothing'} (it takes {', '.join(x for x in mods if x) or 'nothing'})")
        if m != held and m in UNPROVEN and m not in PROVEN:
            raise _err(409, f"{m} is not offered yet: Dynamips marks it as not working, and no live boot has shown IOS uses it")
        if m != held:
            ports = _cabled(e, slot)
            if ports:
                raise _err(409, f"{bay_name(slot)} of {name} has a cable on {', '.join(ports)}: remove the cable first")
        was[str(slot)], norm[str(slot)] = held, m
        if m == default:
            new.pop(slot, None)             # empty, or a bay's own default card (the 7200's I/O card): nothing in the file
        else:
            new[slot] = m
    if prev is not None:
        prev["slots"] = was
    _write(e, new)
    return {"op": "set_slots", "id": int(e.get("id")), "slots": norm}


def hook_ops(ops):
    """The engine's one place every lab edit goes through (l6f_ops.apply, called by engine.Lab.apply and by its replay
    over an external change) learns set_slots. Every other op goes on exactly as before. Once only."""
    base = ops.apply
    if getattr(base, "decc_slots", False):
        return
    def apply(tree, op, prev=None):
        if isinstance(op, dict) and op.get("op") == "set_slots":
            return apply_slots(tree.getroot() if hasattr(tree, "getroot") else tree, op, prev)
        return base(tree, op, prev)
    apply.decc_slots = True
    apply.__doc__ = base.__doc__
    ops.apply = apply


def _running(lab, user, live):
    return set(live.remote_running(lab))


def op_set_slots(lab, op, user, cookie, live=None):
    """The runtime side of set_slots (live.do_op has checked the role and the lab's lock): a module goes in or out only
    while the router is stopped, as on the real chassis."""
    live = live or sys.modules["live"]
    try:
        nid = int(op.get("id"))
    except (TypeError, ValueError):
        raise core.Fail(400, "set_slots: id must be a device number")
    starting = False
    try:                                         # a start asked and not done yet builds from the slots as they are now
        import placement                         # (full review 12-06, C10: changed under it, it booted half the old way)
        starting = placement.in_flight(lab.tree.getroot().get("id"), nid)
    except Exception:
        logging.exception("in-flight start of %s not read", nid)
    if starting or nid in _running(lab, user, live):
        with lab.lock:
            name = (live.unl.view(lab.tree)["nodes"].get(nid) or {}).get("name") or "the router"
        raise core.Fail(409, f"{name} is starting: change its modules once it runs and is stopped" if starting
                        else f"stop {name} to change its modules")
    clean = {"op": "set_slots", "id": nid, "slots": op.get("slots")}      # `was` is the page's own (its undo step)
    try:
        return lab.apply(clean, user["username"])
    except live.unl.OpError as err:
        raise core.Fail(err.code, err.msg)


def _open_lab(c):
    live, engine = sys.modules["live"], sys.modules["engine"]
    return engine.get(live.lab_file(c.user))


def r_slots(c):
    try:
        nid = int(c.q.get("node"))
    except (TypeError, ValueError):
        raise core.Fail(400, "node is required")
    lab = _open_lab(c)
    with lab.lock:
        e = next((n for n in lab.tree.getroot().iter("node") if n.get("id") == str(nid)), None)
        if e is None:
            raise core.Fail(404, f"no device {nid}")
        typ, template, slots = e.get("type"), e.get("template"), current(e) if e.get("type") == "dynamips" else {}
    return {"node": nid, "template": template, "bays": bays(template, slots) if typ == "dynamips" else []}


# ---------------------------------------------------------------- part consoles
PART_NAME = re.compile(r"[a-z]{1,8}[0-9]{0,2}")
PLAN = "multivm.json"                 # written by the agent in the device's folder (agent/l6d_multirun.py)
_defs = {}


def _bundle_def(template):
    import l6d_multivm
    if template not in _defs:
        _defs[template] = l6d_multivm.definition(template)
    return _defs[template]


def part_label(name):
    """"vfp" -> "VFP", "iom2" -> "IOM 2"."""
    m = re.fullmatch(r"([a-z]+)([0-9]*)", str(name))
    return f"{m.group(1).upper()} {m.group(2)}".strip() if m else str(name).upper()


def parts_of(node, nid, defn=None):
    """[{name, label, control}] of a device made of several VMs, the control part first; [] for any other device (or one
    whose parts cannot be laid out, e.g. too many ports: its start says why)."""
    import l6d_multivm
    t = node.get("template")
    if not l6d_multivm.is_bundle(t):
        return []
    try:
        tpl = defn if defn is not None else _bundle_def(t)
        _, parts, _ = l6d_multivm.expand(node, tpl, 0, int(nid))
    except Exception:
        return []
    return [{"name": p["name"], "label": part_label(p["name"]), "control": i == 0} for i, p in enumerate(parts)]


def r_parts(c):
    nodes = core.lab_nodes(core.need_lab(c.user)) or {}
    out = {}
    for nid, a in nodes.items():
        p = parts_of(a, nid)
        if p:
            out[str(nid)] = p
    return out


def plan_console(workdir, part):
    """The console socket of a running device's part `part`, from the plan its agent wrote; Fail with the sentence."""
    try:
        with open(os.path.join(workdir, PLAN)) as f:
            plan = json.load(f)
    except (OSError, ValueError):
        raise core.Fail(409, "start the device first")
    for p in (plan.get("parts") or [])[1:]:
        if isinstance(p, dict) and p.get("name") == part and p.get("console"):
            return str(p["console"])
    raise core.Fail(404, f"this device has no part {part_label(part)} with a console of its own")


class _Unix:
    """One open part console on this server: recv(n), sendall(bytes), close() (what gconsole.pump drives)."""

    def __init__(self, sock):
        self.sock, self.proto, self._closed = sock, "console", False

    def recv(self, n=1 << 16):
        return self.sock.recv(n)

    def sendall(self, data):
        self.sock.sendall(data)

    def settimeout(self, t):
        self.sock.settimeout(t)

    def close(self):
        if self._closed:
            return
        self._closed = True
        for end in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                end()
            except OSError:
                pass


def open_part(lab_id, node, tenant, part, cl=None, agent_dir=None, opener=None):
    """The serial console of a running device's part -> a channel. A device on a member is asked of its agent; one this
    server's own agent runs is reached at its socket here."""
    cl = cl if cl is not None else sys.modules.get("cluster")
    member = cl.member_of(lab_id, node) if cl is not None and getattr(cl, "CTL", None) is not None else None
    if member:
        import gconsole
        try:
            return (opener or gconsole.open_screen)(lab_id, node, tenant, f"part:{part}")
        except core.Fail as e:
            if "what is vnc" in str(e.msg):         # an agent from before part consoles names the kinds it knows
                raise core.Fail(409, "the agent on the machine this device runs on is older than part consoles: update that machine's agent")
            raise
    if agent_dir is None:
        agent_dir = sys.modules["live"].agent_dir
    path = plan_console(agent_dir(lab_id, node), part)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    try:
        s.connect(path)
    except OSError as e:
        s.close()
        raise core.Fail(409, f"the console of {part_label(part)} does not answer: {e}")
    s.settimeout(None)
    return _Unix(s)


def _say(handler, msg):
    """The WebSocket opens only to say why not (as the terminal says it: red text in the console), and closes."""
    import term
    term.ws_handshake(handler)
    try:
        term.ws_send(handler.connection, f"\r\n\x1b[31m{msg}\x1b[0m\r\n".encode())
        term.ws_send(handler.connection, b"", opcode=8)
    except OSError:
        pass


def part_console(handler, user, cookie, q, opener=open_part):
    import gconsole, term
    lab, tenant = core.need_lab(user), str(user["tenant"])
    try:
        node = str(int(q.get("node", 0)))
    except (TypeError, ValueError):
        raise core.Fail(400, "node must be a device number")
    a = (core.lab_nodes(lab) or {}).get(node)
    if not a:
        raise core.Fail(404, "no such node")
    try:
        if not q.get("ticket"):
            raise term.TicketError(403, "a console opens with a one-time ticket: reload this page")
        term.hub.redeem(q["ticket"], user["username"], lab, node)
    except term.TicketError as e:
        return _say(handler, e.msg)
    part = str(q.get("part") or "")
    parts = parts_of(a, node)
    if not PART_NAME.fullmatch(part) or part not in [p["name"] for p in parts]:
        return _say(handler, f"{a.get('name') or 'this device'} has no part {part_label(part) or 'by that name'}")
    if part == parts[0]["name"]:
        return _say(handler, f"{part_label(part)} is the control part: its console is the device's own Console")
    try:
        ch = opener(core.lab_uuid(lab, cookie), node, tenant, part)
    except core.Fail as e:
        return _say(handler, e.msg)
    term.ws_handshake(handler)
    gconsole.pump(handler.connection, ch)


def r_part_console(c):
    import term
    if not term.origin_ok(c.handler):
        raise core.Fail(403, "a console opens only from this server's own pages")
    part_console(c.handler, c.user, c.cookie, c.q)
    return core.SENT


# ---------------------------------------------------------------- console logins
# The vendors' public factory user names, by family (never a password). A definition that names its own
# (`factory_user:` in its apply or export method) is read first.
FACTORY_USER = {
    **dict.fromkeys(("vmx", "vmxvcp", "vqfxre", "vsrx", "vsrx30", "vsrxng", "vjunosrouter", "vjunosswitch", "junipervrr"), "root"),
    **dict.fromkeys(("veos", "veosr", "arubacx", "mikrotik", "paloalto", "nxosv9k", "titanium"), "admin"),
    **dict.fromkeys(("timos", "timos-ng", "timoscpm", "timoscpm-ng"), "admin"),
    **dict.fromkeys(("vtedge", "vtsmart", "vtbond", "catvedge", "catcontrol", "catvalid", "catc8k", "catc1k"), "admin"),
    "vyos": "vyos",
}


def _walk(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from _walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from _walk(v)


def login_of(template, image="", methods=None, family=None):
    """(asks, factory user name or None) of a device's family: asks = one of its config methods takes the login from the
    device's settings (`access: node_settings`)."""
    try:
        import cfgrunner, l6d_multivm
        ms = (methods or cfgrunner.methods)(template)
        fam = family if family is not None else l6d_multivm.config_family(template, image)
    except Exception:
        return False, None
    found = list(_walk(list(ms)))
    asks = any(d.get("access") == "node_settings" for d in found)
    named = next((str(d["factory_user"]) for d in found if d.get("factory_user")), None)
    return asks, (named or FACTORY_USER.get(str(fam))) if asks else None


def needs_of(template, image="", methods=None):
    """(enable, licence): the family's methods type an enable secret (`privilege: enable`, `{node_enable_secret}`), or a
    licence text kept in the device's settings (`licence.source: node_settings`). Audit 12-13, D2-03: every reason said
    "enter it in the device's settings" and the page had no field for either."""
    try:
        import cfgrunner
        found = list(_walk(list((methods or cfgrunner.methods)(template))))
    except Exception:
        return False, False
    enable = any(d.get("privilege") == "enable" or "{node_enable_secret}" in str(d.get("send") or "") for d in found)
    licence = any(isinstance(d.get("licence"), dict) and d["licence"].get("source") == "node_settings" for d in found)
    return enable, licence


def _settings_file(c):
    auto = sys.modules.get("auto")
    if auto is None:
        import auto
    path, lab = auto.lab_file(c)
    return auto, path, lab


def boot_asks(template, methods=None):
    """True when the family's start from its saved config is typed on its console with the device's own login or enable
    secret: the page's "Boot from saved needs ..." hints are for those alone. A config disk the device reads asks for
    neither (A9, G step 3: the ASAv's day0 CD), though reading its config back still may."""
    try:
        import cfgrunner
        apply = (methods or cfgrunner.methods)(template)[0]
    except Exception:
        return True                                           # unknown: the hint stays, as before
    return any(d.get("access") == "node_settings" or d.get("privilege") == "enable" for d in _walk(apply))


def logins(nodes, push, has_config, login=login_of, needs=needs_of, boot=boot_asks):
    """{node: {asks, factory_user, user, has_password, has_config}} of the devices whose family asks a login; with
    `enable_asked, has_enable` / `licence_asked, has_licence` where the family types an enable secret or a licence.
    has_config: a saved config is there AND its start types it in with these (boot_asks)."""
    out = {}
    for nid, a in nodes.items():
        asks, factory = login(a.get("template"), a.get("image") or "")
        if not asks:
            continue
        s = push.get(str(nid)) or {}
        out[str(nid)] = {"asks": True, "factory_user": factory, "user": s.get("user") or factory or "",
                         "has_password": bool(s.get("password")), "no_password": s.get("password") == "",
                         "has_config": bool(has_config(nid)) and boot(a.get("template"))}
        enable, licence = needs(a.get("template"), a.get("image") or "")
        if enable:
            out[str(nid)].update(enable_asked=True, has_enable=bool(s.get("enable")), no_enable=s.get("enable") == "")
        if licence:
            out[str(nid)].update(licence_asked=True, has_licence=bool(s.get("licence")))
    return out


def r_logins(c):
    auto, path, lab = _settings_file(c)
    nodes = core.lab_nodes(lab) or {}
    push = auto.load(path).get("push") or {}
    try:
        eng = _open_lab(c)
        import unl
        with eng.lock:
            saved = {str(n): bool(unl.startup_config(eng.tree, int(n))) for n in nodes if str(n).isdigit()}
    except Exception:
        saved = {}
    return logins(nodes, push, lambda n: saved.get(str(n)))


def r_login_post(c):
    live = sys.modules.get("live")
    if live is not None:
        live.can_edit(c.user)
    elif c.user.get("role") == "user" or c.user.get("lab_level"):
        raise core.Fail(403, c.user.get("lab_say") or "your role can run labs but not change them")
    body = c.body if isinstance(c.body, dict) else {}
    auto, path, lab = _settings_file(c)
    try:
        node = str(int(body.get("node")))
    except (TypeError, ValueError):
        raise core.Fail(400, "node must be a device number")
    a = (core.lab_nodes(lab) or {}).get(node)
    if not a:
        raise core.Fail(404, "no such node")
    user = str(body.get("user") or "").strip()
    password = "" if body.get("password") is None else str(body.get("password"))
    none = body.get("no_password") is True                   # a device whose login really has no password (audit 12-13, D2-04)
    sign_in = "user" in body or "password" in body or none    # a save of only the enable secret or licence leaves the login
    # an enable secret that is empty ("": ASA 8 asks and takes Enter) is kept as that; None takes a saved one out again, as
    # the push settings do (auto.py; D2-04). A licence has no empty one
    extra = {k: None if body[k] is None or k == "licence" and body[k] == "" else str(body[k]) for k in ("enable", "licence") if k in body}
    if sign_in and not user:
        raise core.Fail(400, "enter the device's user name")
    if len(user) > 100 or len(password) > 100 or len(extra.get("enable") or "") > 100:
        raise core.Fail(400, "a user name, password or enable secret is at most 100 characters")
    if len(extra.get("licence") or "") > 20000:
        raise core.Fail(400, "a licence text is at most 20000 characters")
    if not sign_in and not extra:
        raise core.Fail(400, "nothing to save")
    with auto.lock:
        d = auto.load(path)
        s = d.setdefault("push", {}).setdefault(node, {})
        if sign_in and not none and not password and not s.get("password"):
            raise core.Fail(400, "enter the device's password, or say it has none")
        if sign_in:
            s["user"] = user
        if password or none:
            s["password"] = "" if none else password      # "": typed as an empty answer; None (unset) still asks for one
        s.update({k: v for k, v in extra.items() if v is not None})
        for k in [k for k, v in extra.items() if v is None]:
            s.pop(k, None)
        auto.save(path, d, c, lab)
    return {"node": int(node), "user": s.get("user") or "", "has_password": bool(s.get("password")),
            "no_password": s.get("password") == "", "has_enable": bool(s.get("enable")), "no_enable": s.get("enable") == "",
            "has_licence": bool(s.get("licence"))}


# ---------------------------------------------------------------- wiring
def install(live=None, ops=None):
    """Called at import inside the service (live is loaded): set_slots joins the runtime ops and the engine's op table.
    A stand-in live (the launcher's tests) has no op table: nothing is wired."""
    live = live if live is not None else sys.modules.get("live")
    if not isinstance(getattr(live, "RUNTIME", None), dict):
        return False
    live.RUNTIME["set_slots"] = op_set_slots
    if ops is None:
        import l6f_ops as ops
    hook_ops(ops)
    return True


ROUTES = {("GET", "/lab/decc/slots"): r_slots, ("GET", "/lab/decc/parts"): r_parts, ("GET", "/term/part"): r_part_console,
          ("GET", "/configs/decc/logins"): r_logins, ("POST", "/configs/decc/login"): r_login_post}
core.EXTRA_ROUTES.update(ROUTES)
install()

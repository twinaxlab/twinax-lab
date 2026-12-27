"""Interface names per device family, as scripts and saved labs know them (facts about the devices, kept as data).

A lab file stores a name only for a connected interface; the names of the free ones, and of every interface in the
EVE-compatible API's answers, are made here. Three sources, in this order:
  1. LEGACY: the families whose names follow no pattern a definition file states (a management port first, a slot rule,
     a fixed word): (first names, pattern, first number, ports per slot, first slot). In the pattern {i} is the interface's
     index, {j} its index after the first names plus the first number, {s}/{p} its slot and port.
  2. the family's definition (contract C2: `eth_name` list, `eth_format` such as "Gi{1}", "ge-0/0/{0}", "Eth{1}/{1-8}").
  3. e0, e1, ...
IOL names its ports by group (e0/0..e0/3, then serial groups); VPCS and containers are eth0..; Dynamips by slot module
(and WIC bay).
"""
import re
from unl import MAX_PORTS            # a node's port count is read as at most this (audit 12-13, B1-03)

LEGACY = {
    'a10': (['Mgmt'], 'E{j}', 1, 0, 0),
    'acs': ([], 'G{j}', 0, 0, 0),
    'aruba': (['Not in Use'], 'G0/0/{j}', 0, 0, 0),
    'asa': ([], 'eth{j}', 0, 0, 0),
    'asav': (['Mgmt0/0'], 'Gi0/{j}', 0, 0, 0),
    'bigip': (['Mgmt'], 'E1.{j}', 1, 0, 0),
    'brocadevadx': (['Mgmt1'], 'Port {j}', 1, 0, 0),
    'cda': ([], 'g{j}', 0, 0, 0),
    'cips': (['Mgmt0/0'], 'Gi0/{j}', 0, 0, 0),
    'clearpass': ([], 'eth{j}', 1, 0, 0),
    'coeus': (['M1'], 'P{j}', 1, 0, 0),
    'cpsg': ([], 'eth{j}', 0, 0, 0),
    'csr1000v': ([], 'Gi{j}', 1, 0, 0),
    'csr1000vng': ([], 'Gi{j}', 1, 0, 0),
    'cumulus': (['eth0'], 'swp{j}', 1, 0, 0),
    'extremexos': (['Mgmt'], 'port{j}', 1, 0, 0),
    'firepower': (['eth0 / mgmnt'], 'G0/{j}', 0, 0, 0),
    'firepower6': (['eth0 / mgmnt'], 'G0/{j}', 0, 0, 0),
    'fortinet': ([], 'port{j}', 1, 0, 0),
    'hpvsr': ([], 'Gi{s}/{p}', 0, 1, 1),
    'huaweiusg6kv': (['G0/0/0 / MGMT'], 'G1/0/{j}', 0, 0, 0),
    'infoblox': (['MGNT'], 'LAN{j}', 1, 0, 0),
    'ise': ([], 'G{j}', 0, 0, 0),
    'junipervrr': (['em0'], 'em{i}', 0, 0, 0),
    'mikrotik': ([], 'eth{j}', 1, 0, 0),
    'nsvpx': (['0/1'], '1/{j}', 1, 0, 0),
    'nxosv9k': (['Mgmt0'], 'E1/{j}', 1, 0, 0),
    'olive': ([], 'em{j}', 0, 0, 0),
    'paloalto': (['mgmt'], 'eth1/{j}', 1, 0, 0),
    'phoebe': (['Mgmt'], 'Data{j}', 1, 0, 0),
    'prime': ([], 'G{j}', 0, 0, 0),
    'pulse': (['internal', 'external', 'mgmt'], 'g0/0/{j}', 3, 0, 0),
    'riverbed': (['PRI', 'AUX', 'LAN0_0', 'WAN0_0'], 'em{i}{j}', 0, 0, 0),
    'timoscpm': (['Mgmt', 'SF'], 'CPM should have 2 itf..{j}', 2, 0, 0),
    'timoscpm-ng': (['Mgmt', 'SF'], 'CPM should have 2 itf..{j}', 2, 0, 0),
    'timosiom': (['Mgmt', 'SF'], '1/1/{j}', 1, 0, 0),
    'timosiom-ng': (['Mgmt', 'SF'], '1/1/{j}', 1, 0, 0),
    'titanium': (['Mgmt0'], 'E2/{j}', 1, 0, 0),
    'veos': (['Mgmt1'], 'Eth{j}', 1, 0, 0),
    'vios': ([], 'Gi0/{j}', 0, 0, 0),
    'viosl2': ([], 'Gi{s}/{p}', 0, 4, 0),
    'vmx': (['em0 / fxp0', 'em1 / Internal use'], 'em{i} / ge-0/0/{j}', 0, 0, 0),
    'vmxvcp': (['em0 / fxp0', 'em1 / int'], 'em{i} / ge-0/0/{j}', 0, 0, 0),
    'vmxvfp': (['em0 / fxp0', 'em1 / int'], 'em{i} / ge-0/0/{j}', 0, 0, 0),
    'vqfxpfe': (['em0 / fxp0', 'em1 / int', 'xe-0/0/-1'], 'xe-0/0/{j}', 0, 0, 0),
    'vqfxre': (['em0 / fxp0', 'em1 / int', 'em2 / mgmt'], 'xe-0/0/{j}', 0, 0, 0),
    'vsrx': ([], 'ge-0/0/{j}', 0, 0, 0),
    'vsrxng': (['fxp0'], 'ge-0/0/{j}', 0, 0, 0),
    'vwaas': ([], 'v1/{j}', 0, 0, 0),
    'vwlc': (['srvc-p', 'mgmt-p'], 'g0/0/{j}', 2, 0, 0),
    'vyos': ([], 'eth{j}', 0, 0, 0),
    'xrv': (['Mgmt0/0/CPU0/0'], 'Gi0/0/0/{j}', 0, 0, 0),
    'xrv9k': (['Mgmt0/0/CPU0/0', 'Internal use', 'Internal use'], 'Gi0/0/0/{j}', 0, 0, 0),
}

MODULES = {            # Dynamips slot modules: (prefix per port, ports, "eth" or the line kind; agent/dynrun.py MODULES)
    "NM-1FE-TX": ("fa", 1, "eth"), "NM-16ESW": ("fa", 16, "eth"), "NM-4T": ("s", 4, "serial"),
    "PA-FE-TX": ("fa", 1, "eth"), "PA-2FE-TX": ("fa", 2, "eth"), "PA-GE": ("gi", 1, "eth"), "PA-4E": ("e", 4, "eth"),
    "PA-8E": ("e", 8, "eth"), "PA-4T+": ("s", 4, "serial"), "PA-8T": ("s", 8, "serial"), "PA-A1": ("a", 1, "atm"),
    "PA-POS-OC3": ("po", 1, "pos"),
    "C7200-IO-FE": ("fa", 1, "eth"), "C7200-IO-2FE": ("fa", 2, "eth"), "C7200-IO-GE-E": (("gi", "e"), 2, "eth"),
    "WIC-1T": ("s", 1, "serial"), "WIC-2T": ("s", 2, "serial"),
}
WIC_SLOT = 8           # WIC bay n is kept as slot 8 + n; IOS numbers its ports on slot 0, two per bay: s0/(2n + port)
BUILT_IN = {"c1710": {0: "fa0", 1: "e0"}, "c3725": {0: "fa0/0", 1: "fa0/1"}, "c7200": {0: "fa0/0"}}


def _legacy(rule, count):
    names, pattern, first, mod, slot0 = rule
    out = list(names[:count])
    for i in range(len(out), count):
        j = i - len(names)
        out.append(pattern.format(i=i, j=j + first, s=(j // mod + slot0) if mod else 0, p=(j % mod + first) if mod else 0))
    return out


def _format(eth_format):
    """"<prefix>{<first>}" counts up from first; "<prefix>{<slot>}<sep>{<first>-<ports>}" counts ports within slots."""
    f = {"prefix": "e", "slot": None, "first": 0, "mod": None, "sep": ""}
    m = re.match(r"(.*)\{(.*)\}(.*)\{(.*)\}", eth_format, re.S)
    if m:
        f["prefix"] = m.group(1)
        n = re.match(r"\s*-?\d+", m.group(2))
        f["slot"] = int(n.group(0)) if n else 0
        n = re.search(r"(\d+)-(\d+)", m.group(4))
        if n:
            f.update(first=int(n.group(1)), mod=int(n.group(2)), sep=m.group(3))
        return f
    m = re.match(r"(.*)\{(.*)\}", eth_format, re.S)
    if m:
        f["prefix"] = m.group(1)
        n = re.search(r"(\d+)", m.group(2))
        if n:
            f["first"] = int(n.group(1))
    return f


def from_definition(eth_name, eth_format, count):
    """The names a definition's `eth_name` / `eth_format` give for the first `count` interfaces."""
    if not isinstance(eth_name, (list, tuple)):          # one name, written bare (a number reads back as one: D1-11)
        eth_name = [] if eth_name in (None, "") else [eth_name]
    f = _format(str(eth_format)) if eth_format not in (None, "") else None
    prefix, first = (f["prefix"], f["first"]) if f else ("e", 0)
    out, named = [], 0
    for i in range(count):
        if eth_name and i < len(eth_name) and eth_name[i] not in ("", None):
            out.append(str(eth_name[i]))
            named += 1
            continue
        j = i - named
        if f and f["slot"] is not None and f["mod"]:
            out.append(f"{prefix}{j // f['mod'] + f['slot']}{f['sep']}{j % f['mod'] + f['first']}")
        elif f and f["slot"] is not None:
            out.append(f"{prefix}{f['slot']}{f['sep']}{j + first}")
        else:
            out.append(f"{prefix}{j + first}")
    return out


def family(template):
    """A versioned family ("timos-22", "timoscpm-ng") is named like its base when it has no rule of its own."""
    t = str(template or "")
    return t if t in LEGACY else (t.split("-")[0] if t.split("-")[0] in ("timos", "timoscpm", "timosiom") else t)


def ethernets(node, definition=None):
    """{interface id: name} of a lab node's Ethernet interfaces. `node`: its attributes (type, template, ethernet, and
    for Dynamips its slots as {"slot1": module}); `definition`: its family's definition, when there is one."""
    kind, template = str(node.get("type") or ""), str(node.get("template") or "")
    count = min(MAX_PORTS, max(0, int(node.get("ethernet") or 0)))   # a file that says more (imported) is read as the most
    if kind == "iol":
        return {x + y * 16: f"e{x}/{y}" for x in range(count) for y in range(4)}
    if kind in ("docker", "vpcs"):
        return {i: f"eth{i}" for i in range(1 if kind == "vpcs" and count else count)}
    if kind == "dynamips":
        return {i: n for i, (n, k) in _dynamips(node).items() if k == "eth"}
    template = str((definition or {}).get("based_on") or template)      # a type of the admin's own is named like its base (Duet D-104)
    rule = LEGACY.get(family(template))
    if rule is not None and not (definition or {}).get("eth_name") and not (definition or {}).get("eth_format"):
        return dict(enumerate(_legacy(rule, count)))
    d = definition or {}
    if rule is not None and family(template) != template:      # a versioned family with its own definition keys
        return dict(enumerate(from_definition(d.get("eth_name"), d.get("eth_format"), count)))
    if rule is not None:
        return dict(enumerate(_legacy(rule, count)))
    return dict(enumerate(from_definition(d.get("eth_name"), d.get("eth_format"), count)))


def _dynamips(node):
    """{interface id: (name, kind)} of a Dynamips router's ports: its board's, then each slot's module (`slot<N>`). A module
    in slot 0 (the 7200's I/O card) replaces the board's ports."""
    out = {}
    if not any(str(k) == "slot0" and m in MODULES for k, m in node.items()):
        out = {i: (n, "eth") for i, n in BUILT_IN.get(str(node.get("template") or ""), {}).items()}
    for key, module in node.items():
        m = re.fullmatch(r"slot(\d+)", str(key))
        if m and module in MODULES:
            prefix, ports, what = MODULES[module]
            slot = int(m.group(1))
            for p in range(ports):
                word, n = (prefix[p], p - prefix.index(prefix[p])) if isinstance(prefix, tuple) else (prefix, p)   # each word from 0
                out[16 * slot + p] = (f"{word}0/{2 * (slot - WIC_SLOT) + n}" if slot >= WIC_SLOT else f"{word}{slot}/{n}", what)
    return dict(sorted(out.items()))


def serials(node):
    """{interface id: name} of an IOL node's serial interfaces (groups of four, after the Ethernet groups), or of a
    Dynamips router's point-to-point ports (serial, ATM, POS); a built-in Frame Relay or ATM switch's ports (s0.., a0..:
    l6f_switches)."""
    if str(node.get("type") or "") == "dynamips":
        return {i: n for i, (n, k) in _dynamips(node).items() if k != "eth"}
    if str(node.get("type") or "") in ("frswitch", "atmswitch"):
        import l6f_switches
        return l6f_switches.iface_names(node)
    if str(node.get("type") or "") != "iol":
        return {}
    eth, ser = (min(MAX_PORTS, max(0, int(node.get(k) or 0))) for k in ("ethernet", "serial"))
    return {x + eth + y * 16: f"s{x + eth}/{y}" for x in range(ser) for y in range(4)}

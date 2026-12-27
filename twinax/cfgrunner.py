"""Startup configs in and running configs out, per device family.

A family's definition (devdefs, contract C2) says how a saved config reaches a device (`apply`) and how the running one
is read back (`export`). This module carries both out with twinax's own parts, the same way for every family and machine:

  before the start   delivery(): what the device's machine gives it at its first boot, in the launch spec's `day0` shape:
                     a config disk (agent/cfgdisk.py: ISO 9660 or FAT, the Catalyst 9000V profile, the vJunos stick), a
                     start file (VPCS, Dynamips, a flash file), the `ip` lines of a container
  after the boot     Runner.booted() -> after_boot(): the family's console steps, typed through twinax's console path
                     once the console shows what they wait for; once per disk (a wipe makes it a first boot again)
  export             Runner.export(): one device, a selection or the whole lab. The running config is read over the
                     console (an IOL device that is stopped: from its NVRAM; a VPCS: its own save) and kept as the lab's
                     saved config, with one plain result per device
  the lab's side     saved(), boots_saved() and the `set_config` edit of the lab store (contract C1), and the
                     routes of the editor, upload, download, "boot from saved / from scratch" and "delete saved"

Never a built-in login: a console that asks for one is answered only with what the user saved for that device (its
settings: user, password, enable secret, licence). Nothing is typed into a device to get in, and no device config is
changed to read it. Python 3.10+, standard library and PyYAML (through devdefs).
"""
import base64, codecs, contextlib, gzip, hashlib, io, json, logging, os, re, socket, struct, sys, tarfile, threading, time

log = logging.getLogger("twinax.configs")

PUSH_S = 120.0                # a saved config typed into a running device: each answer waited for (a commit takes a while)
STEP_S = 300.0                # one step's wait for what it expects, and how long a booting device is waited for: the lab's own
                              # script timeout where the service runs (Service.timeout: l6f_labmeta.script_timeout), else this
LINE_S = 20.0                 # one typed line's wait for the device to take it
QUIET_S = 0.25                # a prompt counts once nothing more came for this long (a config line can end like a prompt)
ECHO_S = 10.0                 # how long a console may stay silent before a typed line whose echo is not seen gets its Enter
LATE_S = 2.0                  # and one with nothing but log messages behind it once it stood so for this long (D2-09)
REACH_S, READ_S = 60.0, 600.0  # reading a running device's config: the wait for its prompt, and each step's at most, whatever
                              # the lab's script timeout is (that one is a boot's; a day is allowed there)
NO_FLASH = ("its saved config was not given: this device reads it from a file on its own flash (cf3:), which twinax "
            "does not write yet; it started from the config on its flash. Paste the config on its console, or keep it "
            "on the device with its own save")
REPLAY_S = 0.6               # a recorder's replay of the screen that has not begun by then is late (D2-07)
REPLAY_QUIET_S = 0.5         # one that began is over when nothing more came for this long (a lost packet comes again sooner)
REPLAY_MAX_S = 5.0           # and how long it is waited for at most
REPLAY_BYTES = 256 << 10     # the most a recorder replays of one boot (native/console record.rs RING)
SCREEN = 32 << 10            # how much of what a console showed last is looked at (its log lines may stand behind a question)
LOOK_S = 5.0                  # a booting device's console is looked at this often
LOADER_S = 1800.0             # how long a booting device is watched for its boot loader's prompt (a loaded host boots slowly)
MAX_CONFIG = 4 << 20          # a saved config larger than this is refused (the lab file holds it)
EXPORTED, NO_METHOD, NO_ANSWER = "exported", "no export method for this family", "device did not answer"
UNEXPECTED = "it could not be read: an error in twinax lab (the server's log has it)"    # never a class or a path (C1-06)
NONE = {"kind": "none"}
LOGIN = re.compile(r"(?im)^[^\n]*\b(login|user ?name|user)[ \t]*:[ \t]*$")
# a yes/no question's own choices, as devices write them: [yes/no], (y/n), [yes,no], (y or n), (skip/...), or its default
# alone: [yes], [n]
CHOICES = r"[\[(](y(es)?|no?|skip)([ \t]*([/,|]|or\b)[^\])\n]*)?[\])]"
# never a yes/no question that names a password (NX-OS: "enforce secure password standard (yes/no) [y]:"): the saved
# password typed there answered it (audit 12-13, D2-10)
PASSWORD = re.compile(r"(?im)^(?![^\n]*" + CHOICES + r")[^\n]*\bpass(word|code)[^\n:]*:[ \t]*$")
DENIED = re.compile(r"(?i)(login incorrect|incorrect|invalid (login|password|user)|authentication fail|access denied|bad secrets|login failed)")
# a first `enable` that sets the secret asks for it twice (ASA 9: "The enable password is not set. Please set it now.",
# then "Repeat Password:"): the second ask is typed the same secret from the settings, never one of twinax's own
SET_SECRET = re.compile(r"(?i)(repeat|confirm|re-?enter)[^\n]*pass(word|code)[^\n:]*:[ \t]*$")
USER_EXEC = re.compile(r"(?m)^[^\n#>()]*>[ \t]*$")                    # an IOS-style prompt before `enable`
SHELL = re.compile(r"(?m)^[\w.@-]*(%|:[^\n]*[#%$])[ \t]*$")           # a Junos device still in its shell
ANY_PROMPT = re.compile(r"(?m)^[^\n]{0,80}[>#$%\]][ \t]*$")
# a field that asks for a password of any kind (a login's, a new one, its repeat), whatever it ends with: a sign-out word
# typed there becomes its answer (audit 12-13, D2-01: RouterOS's `new password>` was given `/quit`)
ASKS_SECRET = re.compile(r"(?i)pass(word|code)[^\n]*$")
NEW_SECRET = re.compile(r"(?i)\b(new|repeat|retype|re-?enter|confirm|change)\b[^\n]*pass(word|code)[^\n]*$")
NEW_FIELD = re.compile(r"(?im)^[^\n]*\b(new|repeat|retype)\b[^\n]*pass(word|code)[^\n:]*>[ \t]*$")   # RouterOS: `new password>`
# RouterOS 7's first sign-in: the licence text is offered (one key, no), then a new password that the device itself lets be skipped
LICENCE = re.compile(r"(?im)^[^\n]*see the software licen[cs]e\?[ \t]*\[y/n\]:?[ \t]*$")
MAY_SKIP = re.compile(r"(?i)\(ctrl-c to skip\)[^()]*$")
# the console waits for a person's answer, or holds a line typed and not yet entered: an Enter would confirm a reload,
# accept a default, run half a command (audit 12-13, D2-07)
# The choices may have the default after them, with a `?` or `:` anywhere between: "(yes/no) [y]:", "[yes,no] (yes)",
# "(y/n)?  [n]" (D2-10, re-audit 12-14); any other default in brackets counts with its `?` or `:` ("[startup-config]?")
# Or both choices written any other way, then `?`, `:` or a closing bracket: "[Y]es, [N]o, [A]sk later:", "y/n:",
# "(yes/no/[fingerprint])?", "'yes' or 'no':" (readers 12-15, Q4)
YES_NO = r"([\[(]y[\])](es)?|['\"]?\by(es)?\b['\"]?)[ \t]*([,/|]|\bor\b)[ \t]*([\[(]n[\])]o?|['\"]?\bno?\b['\"]?)[^\n]{0,80}?[?:\])]"
PENDING = re.compile(r"(?i)(\[confirm\]|" + CHOICES + r"[ \t?:]*([\[(][^\])\n]*[\])][ \t?:]*)?|" + YES_NO + r"|\][ \t]*[?:])[ \t]*$")
# a question with its answer typed behind it and not entered: "[confirm]y", "[yes/no]: yes" (Q6)
ANSWERED = re.compile(r"(?i)(\[confirm\]|" + YES_NO + r"|[\[(](yes|no|y|n)[\])][ \t]*[?:]|\][ \t]*\?)[ \t]*[\w./:-]{1,60}[ \t]*$")
# a prompt with something typed behind it, by the prompts devices have: `R1#`, `*A:Dut-A#`, `root@h:~$`; `[admin@MikroTik] >`,
# `[admin@MikroTik] /ip address>`, `[root@h ~]#`; `FGT #`, `FGT (global) #`, `root@:~ #`; `(Cisco Controller) >`; `<HUAWEI>`,
# `[HUAWEI]` (Q6). Never a boot's "Loading:100% done".
# And (V7): `[root@bigip1:Active:Standalone] config #`, `[admin@MikroTik] <SAFE>`, `root@(bigip1)(cfg-sync Standalone)(tmos)#`,
# pfSense's `[2.7.0-RELEASE][root@fw]/root:`, `* X440.1 #`, `(Aruba7005) [mynode] (config) #`, `PS C:\\Users\\Admin>`
HALF_TYPED = re.compile(r"^(?![^\n>#$]*\b\d{1,3}%)(?:[*!]{0,2}[\w.@()\[\]:/\\~+-]{1,63}[>#$%]"
                        r"|\[[^\]\n]{1,60}\][ \t]?(?:/[^\n>#$%]{0,60})?[>#$%]"
                        r"|\[[\w.-]+@[^\]\n]{1,80}\][ \t]?[^\n>#$%]{0,60}[>#$%]|[\w.-]+@\([^\n#]{1,160}\)[ \t]?#"
                        r"|(?:\[[^\]\n]{1,40}\]){2}[^\s:]{0,60}:(?=[ \t]*[A-Za-z/!?.])|(?:PS[ \t])?[A-Za-z]:\\[^\n>]{0,200}>"
                        r"|(?:[*!]{1,2}[ \t]?)?[\w.@:~/+-]{1,40}(?:[ \t]\([^)\n]{1,40}\))?[ \t][>#$](?=[ \t]*[A-Za-z/!?.])"
                        r"|\([^)\n]{1,40}\)[ \t]?(?:[\w-]{0,20}|[*^]?\[[^\]\n]{1,60}\](?:[ \t]?\([^)\n]{1,40}\))?)[ \t]?[>#](?=[ \t]*[A-Za-z/!?.])"
                        r"|<[A-Za-z~*][\w.~/-]{0,62}>(?=[ \t]*[A-Za-z?])(?![^\n]*</)"
                        r"|\[(?!(?i:info|warn|warning|error|debug|ok|failed|notice|trace|fatal|crit|critical|alert|emerg)\])"
                        r"[~*]?[A-Za-z][\w./:-]{0,62}\](?=[A-Za-z?]))[ \t]*(?P<typed>\S[^\n]*)$")
# a log message: to the end of its line, with the time and the place in front of it; a kernel's or a syslog's whole line.
# One behind a question hid it (Q5), one behind a prompt read as a line typed there
LOG_TEXT = re.compile(r"(?:\d{1,8}: )?[*.]?(?:(?:RP|LC)/[\w/]+:)?(?:(?:\d{4} )?[A-Z][a-z]{2} +\d{1,2} (?:\d{4} )?\d\d:\d\d:\d\d(?:[^\n%]|%\$){0,100}|"
                      r"\d[\dwdhy:.]{2,14}: )?(?:%[A-Z][A-Z0-9_]*(?:-[A-Z0-9_]+)*-\d-[A-Za-z0-9_]+ ?:|%%\d\d[A-Z]\w*/\d/\w+)[^\n]*$|"
                      r"\[ *\d+\.\d{6}\] [^\n]*$|"
                      r"^[*.]?(?:\d{4} )?[A-Z][a-z]{2} +\d{1,2} (?:\d{4} )?\d\d:\d\d:\d\d[ .+-][^\n]*$")
# first-boot questions of a factory-fresh device and the answer that leaves it at its plain CLI, unconfigured (D2-02)
FIRST_BOOT = [(re.compile(r"(?i)initial configuration dialog\?\s*\[yes/no\]:?\s*$"), "no"),
              (re.compile(r"(?i)terminate autoinstall\?\s*\[yes\]:?\s*$"), "yes"),
              (re.compile(r"(?i)pre-configure firewall now through interactive prompts\s*\[yes\]\?\s*$"), "no")]
# "% Command incomplete.", "Command rejected: ...", "% 10.0.0.0 overlaps with Gi0/0", "% Cannot ...": never a `%Warning`, nor a
# log message ("%LINK-3-UPDOWN: ... failed") printed meanwhile (D2-05)
REFUSED_LINE = re.compile(r"(?im)^\s*(%\s*(invalid|incomplete|ambiguous|unknown|unrecognized|bad|error)|syntax error|error:|unknown command|"
                          r"%?\s*command (incomplete|rejected)\b|%(?![\w-]+-\d-\w+ ?:)(?!\s*warning)[^\n]*\b(overlaps?|cannot|could not|unable to|"
                          r"rejected|failed|not (allowed|supported|permitted|valid|available|enough)|already (in use|assigned))\b|"
                          r"bad command name|invalid input|\^\s*$)")
# the same, and how a device says that this login may not see its config (Duet B-323): a printout of a few rows that holds one
# is no configuration
REFUSED_READ = re.compile(REFUSED_LINE.pattern + r"|(?im:permission denied|access denied|not (?:authori[sz]ed|allowed|permitted)\b|"
                          r"^\W*(?:invalid|unknown|unrecognized) (?:command|input|expression)|cannot execute)")
CONFIG_MODE = re.compile(r"(?m)^[^\n#>]{0,80}\(config[^)\n]*\)[ \t]*#[ \t]*\r?$")     # `R1(config-if)#`: someone is at work there
IOS_CHATTER = re.compile(r"Building configuration\.\.\.|Current configuration\s*:(.*bytes|\s*)")
REDACTED = re.compile(r"/\* SECRET-DATA \*/|<removed>")



def _identity(node):
    """What tells one device from another that took its number: its hardware id where it has one, its name and type."""
    return (str(node.get("uuid") or ""), str(node.get("name") or ""), str(node.get("template") or ""), str(node.get("type") or ""))

class ConfigError(Exception):
    """A config that could not be given or read; `result` is the word for it, the message the sentence the user reads."""
    result = "failed"


class Silent(ConfigError):
    """The console did not show what was waited for."""
    result = "no_answer"


class NotUp(Silent):
    """A booting device's console did not come up within the lab's time limit."""


class NeedsLogin(ConfigError):
    """The console asks for a login the device's settings do not hold (or refused the one they hold)."""
    result = "login"


class NotRunning(ConfigError):
    result = "not_running"


class Unreachable(ConfigError):
    result = "no_answer"


class Busy(ConfigError):
    """A person's question or half-typed line is on the console: nothing is typed into it (D2-07)."""


class Restart(ConfigError):                                       # a failure where no caller restarts (an export)
    """A step restarted the device (its `restart_if` showed, its `restart_send` was typed): the steps run once more from the
    device's next boot (A27: vEOS's `zerotouch disable` writes its file and reboots; a save before that is refused)."""
    def __init__(self, send, wait=None):
        super().__init__("the device asked for a restart")
        self.send, self.wait = send, wait


class Superseded(Exception):
    """The device booted again while its saved config was waited on: the work of that older boot ends here, silently
    (booted() says what the newer boot gets). Never a ConfigError: no "failed" is said for it."""


# ---------------------------------------------------------------- the families' methods
def methods(template):
    """(apply, export) of a family; ({"kind": "none"}, {"kind": "none"}) for one twinax has no definition of."""
    try:
        import devdefs, l6d_multivm         # a device of several VMs: its control part's family (brief L6d)
        t = l6d_multivm.config_family(template)
        return devdefs.apply_method(t), devdefs.export_method(t)
    except Exception:                       # no such family, a definition that cannot be read: nothing is done, never a crash
        return dict(NONE), dict(NONE)


def gives(template):
    """Does a twinax builder give this family its saved config at boot (so nothing else has to)? A Dynamips router's is
    its own builder's part; a file on a device's own flash needs the builder that owns that disk."""
    a = methods(template)[0]
    if a.get("kind") == "config_disk":
        return (a.get("media") or {}).get("filesystem") != "node_flash"
    return a.get("kind") in ("console", "startup_file", "netns_commands", "iol_nvram")


_EXEC, _CONF = r"(?m)^[^\r\n#>()]+#[ \t]*\r?$", r"\(config[^)]*\)#"
_XR = {"kind": "console", "access": "node_settings", "format": "iosxr_cli", "steps": [
    {"expect": _EXEC, "send": "configure terminal"}, {"expect": _CONF, "send_lines": "startup_config", "line_expect": r"\r?\n", "not_last": "end"},
    {"send": "commit", "expect": _CONF, "refused": r"(?im)^% failed to commit"}, {"send": "end", "expect": _EXEC}]}
# a language's console way, borrowed from the family that has it written down: {format: (family, {its line: this one's})}
PUSH_AS = {"ios_cli": ("viosl2", {}), "nxos_cli": ("viosl2", {"write memory": "copy running-config startup-config"}),
           "junos_set": ("junipervrr", {}), "junos_hierarchical": ("junipervrr", {"load set terminal": "load merge terminal"})}


def push_method(template):
    """How a saved config is typed into this family while it runs: a console method, None where the CLI takes config lines
    at its prompt (FortiOS, VPCS, a shell), False where it cannot be typed at all. A push typed an IOS config at `R1>`: not
    one line was taken, and it said "Pushed 184 lines" (final audit, Duet B-316)."""
    a, e = methods(template)
    if a.get("kind") == "console":
        return a
    fmt = str(e.get("format") or "")
    if fmt.endswith("_xml"):
        return False
    if fmt == "iosxr_cli":
        return _XR
    if a.get("kind") in ("iol_nvram", "dynamips_hypervisor") or _own_way(template) == "start file":
        fmt = "ios_cli"                                   # IOS itself, and cEOS, whose CLI is the same here
    if fmt not in PUSH_AS:
        own = methods({"asa_cli": "asa"}.get(fmt, ""))[0]
        return own if own.get("kind") == "console" else None
    family, words = PUSH_AS[fmt]
    m = methods(family)[0]
    return {**m, "steps": [{**s, **({"send": words[s["send"]]} if s.get("send") in words else {})} for s in m["steps"]]}


def _own_way(template):
    """How a saved config reaches a container of one of twinax's own types (live.day0_delivery), or None."""
    import sys
    et = sys.modules.get("enginetypes")                  # the service's own, never loaded from here (_part)
    t = et.STORE.get(str(template)) if et is not None and et.devtypes.ID_OK.match(str(template)) else None
    if not t or t.get("node_type") != "docker":
        return None
    import day0files
    return "start file" if any(f["lab_config"] for f in day0files.declared(t)) else "network lines"


def ways(template):
    """What the editor shows for a family: how its saved config reaches it, and whether its running one can be read."""
    a, e = methods(template)
    if a.get("kind") in (None, "none") and (own := _own_way(template)):
        return {"apply": own, "export": False}
    if a.get("kind") == "config_disk" and (a.get("media") or {}).get("filesystem") == "node_flash":
        return {"apply": "not given yet: it boots from its own flash", "export": e.get("kind") not in (None, "none")}
    how = {"config_disk": "config disk", "console": "typed into its console", "iol_nvram": "start file", "startup_file": "start file",
           "netns_commands": "network lines", "dynamips_hypervisor": "start file"}.get(a.get("kind"))
    if a.get("kind") == "config_disk" and a.get("phase") in ("after_boot", "first_boot_console"):
        how = "config disk, loaded from its console"
    return {"apply": how, "export": e.get("kind") not in (None, "none")}


def takes(template):
    """Does this family take a startup config, or day-0 files of its own type? (what the editor opens and a config set keeps)"""
    if ways(template)["apply"]:
        return True
    et = sys.modules.get("enginetypes")
    t = et.STORE.get(str(template)) if et is not None and et.devtypes.ID_OK.match(str(template)) else None
    if not t:
        return False
    import day0files
    return bool(day0files.declared(t))


# ---------------------------------------------------------------- the lab's saved configs (the lab store's tree, C1)
def saved(tree, nid):
    """The saved config of node `nid` as the lab keeps it: text, bytes that are not text, or None."""
    import unl
    return unl.startup_config(tree, nid)


def _node_el(tree, nid):
    for n in tree.getroot().iter("node"):
        if n.get("id") == str(int(nid)):
            return n
    return None


def boots_saved(tree, nid):
    n = _node_el(tree, nid)
    return n is not None and str(n.get("config")) == "1"


def set_config(tree, op, prev=None):
    """The lab edit `{"op": "set_config", "node": id, "config": text | None, "boot_from_saved": bool}` (contract C1) on a
    lab's tree; unl.apply calls this. `config` = the node's saved config ("" or None deletes it), `boot_from_saved` =
    whether it boots from it; either may be left out, not both. Checked before the lab is touched: a refused edit
    changes nothing. `prev` gets what was replaced (an undo is the same edit with those values). A deleted config also
    turns "boot from saved" off: there is nothing to boot from. `b64: true` = `config` is base64 of bytes that are
    not text (only an undo sends that: what the lab held is put back exactly)."""
    import xml.etree.ElementTree as ET
    nid = _int(op.get("node"))
    node = _node_el(tree, nid)
    if node is None:
        raise ValueError(f"no node {nid}")
    if "config" not in op and "boot_from_saved" not in op:
        raise ValueError("set_config needs config or boot_from_saved")
    out = {"op": "set_config", "node": nid}
    if "config" in op:
        data = op["config"]
        if data is not None and not isinstance(data, str):
            raise ValueError("a saved config is text")
        if op.get("b64") and data:
            try:
                base64.b64decode(data, validate=True)
            except ValueError:
                raise ValueError("a saved config kept as bytes is base64")
            out["b64"] = True
        if data and len(data.encode("utf-8")) > MAX_CONFIG:
            raise ValueError(f"a saved config holds at most {MAX_CONFIG >> 20} MB")
        out["config"] = data or None
    if "boot_from_saved" in op:
        if not isinstance(op["boot_from_saved"], bool):
            raise ValueError("boot_from_saved is true or false")
        out["boot_from_saved"] = op["boot_from_saved"]
    root, old = tree.getroot(), {}
    if "config" in out:
        obj = root.find("objects")
        cfgs = obj.find("configs") if obj is not None else None
        before = saved(tree, nid)
        old["config"] = before if isinstance(before, str) or before is None else base64.b64encode(before).decode()
        if isinstance(before, bytes):
            old["b64"] = True
        for c in list(cfgs.findall("config")) if cfgs is not None else []:
            if c.get("id") == str(nid):
                cfgs.remove(c)
        if out["config"]:
            if obj is None:
                obj = ET.SubElement(root, "objects")
            if cfgs is None:
                cfgs = ET.SubElement(obj, "configs")
            ET.SubElement(cfgs, "config", {"id": str(nid)}).text = \
                out["config"] if out.get("b64") else base64.b64encode(out["config"].encode("utf-8")).decode()
        elif "boot_from_saved" not in out and str(node.get("config")) == "1":
            out["boot_from_saved"] = False
    if "boot_from_saved" in out:
        old["boot_from_saved"] = str(node.get("config")) == "1"
        node.set("config", "1" if out["boot_from_saved"] else "0")
    if prev is not None:
        prev.update(old)
    return out


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValueError(f"bad node number: {v!r}")


# ---------------------------------------------------------------- what a device is given before it starts
def serial_of(lab_id, nid):
    """A Catalyst 9000V's serial number: 12 capital hex digits, made once from the lab and the node, so every boot of
    the same device shows the same one (the profile is written again at each start)."""
    return hashlib.sha256(f"twinax-serial/{lab_id}/{int(nid)}".encode()).hexdigest()[:12].upper()


def vswitch_profile(p, lab_id, nid):
    """The Catalyst 9000V's `vswitch.xml` from its definition's numbers (board, port count, port entries on one ASIC)."""
    asic = p.get("asic") or {}
    lines = ['<?xml version="1.0"?>', "<switch>", f"  <board_id>{int(p['board_id'])}</board_id>",
             f"  <prod_serial_number>{serial_of(lab_id, nid)}</prod_serial_number>", f"  <port_count>{int(p['port_count'])}</port_count>"]
    for i in range(1, int(p.get("port_entries") or p["port_count"]) + 1):
        lines += [f'  <port lpn="{i}">', f"    <asic_id>{int(asic.get('id') or 0)}</asic_id>", f"    <asic_ifg>{int(asic.get('ifg') or 0)}</asic_ifg>",
                  f"    <asic_slice>{int(asic.get('slice') or 0)}</asic_slice>", "  </port>"]
    return "\n".join(lines + ["</switch>"]) + "\n"


def _tar_gz(members):
    """{path: bytes} as a .tgz with the same bytes for the same files (no time, no owner in it)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as t:
        made = set()
        for path in sorted(members):
            parts = path.split("/")
            for i in range(1, len(parts)):
                d = "/".join(parts[:i])
                if d not in made:
                    made.add(d)
                    info = tarfile.TarInfo(d)
                    info.type, info.mode = tarfile.DIRTYPE, 0o755
                    t.addfile(info)
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(members[path]), 0o644
            t.addfile(info, io.BytesIO(members[path]))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0, filename="") as g:
        g.write(raw.getvalue())
    return out.getvalue()


def _body(content, text, method, lab_id, nid):
    """One file's bytes from its definition's content word -> (bytes or None when there is nothing to put in it, always)."""
    if content == "startup_config":
        return (text.encode("utf-8") if isinstance(text, str) else text) if text else None, False
    if content == "vswitch_profile":
        p = (method.get("prepare") or {}).get("vswitch_profile") or {}
        return vswitch_profile(p, lab_id, nid).encode(), bool(p.get("keep_after_first_boot"))
    if content in ("empty", None):
        return b"", False
    if isinstance(content, dict) and "text" in content:
        return str(content["text"]).encode("utf-8"), False
    if isinstance(content, dict) and "md5" in content:          # IOSv reads ios_config.txt only beside its MD5 (ios_config_checksum)
        body, every = _body(content["md5"], text, method, lab_id, nid)
        return (hashlib.md5(body).hexdigest().encode() if body is not None else None), every
    if isinstance(content, dict) and isinstance(content.get("tar_gz"), dict):
        inner = {}
        for path, c in content["tar_gz"].items():
            body, _ = _body(c, text, method, lab_id, nid)
            if body is None:
                return None, False
            inner[str(path)] = body
        return _tar_gz(inner), False
    raise ConfigError(f"this family's definition names a file content twinax does not know: {content!r}")


def _bus(method):
    """Where the guest looks for its config disk: a FreeBSD guest told to mount /dev/vtbdN reads a virtio disk."""
    sends = " ".join(str(s.get("send") or "") for s in method.get("steps") or [] if isinstance(s, dict))
    if "/dev/vtbd" in sends:
        return "virtio"
    return {"cdrom": "ide", "disk": "virtio"}.get((method.get("media") or {}).get("attach"))


def disk_plan(template, text, lab_id, nid, definition=None):
    """A config-disk family's disk for this start -> {"files": {path: bytes}, "always": [paths given at every boot],
    "dirs": [empty folders], "format", "label", "exact_label", "bus", "image", "options"} or None (no disk: another
    transport, or nothing to put on one). `text` = the saved config to give, None when the node boots from scratch."""
    a = methods(template)[0]
    media = a.get("media") or {}
    if a.get("kind") != "config_disk" or media.get("filesystem") == "node_flash":
        return None
    files, always, dirs = {}, [], []
    for path, content in (a.get("files") or {}).items():
        path = str(path)
        if content == "empty_dir":
            dirs.append(path.strip("/"))
            continue
        body, every = _body(content, text, a, lab_id, nid)
        if body is None:
            continue
        files[path] = body
        if every:
            always.append(path)
            if "/" in path:                         # the profile also at the top of the disk, where labs made before found it
                files[path.rsplit("/", 1)[1]] = body
                always.append(path.rsplit("/", 1)[1])
    gives_config = any(c == "startup_config" or (isinstance(c, dict) and "tar_gz" in c) for p, c in (a.get("files") or {}).items() if str(p) in files)
    if not gives_config and not always:
        return None                                 # nothing of the lab's to give: no disk (a blank device boots as it comes)
    if not gives_config:
        files = {p: b for p, b in files.items() if p in always}
        dirs = []
    d = definition if definition is not None else _definition(template)
    image, usual, extra = media.get("image"), str(_fact(d, "qemu_options") or ""), str(_fact(d, "cstart") or "")
    if image and image not in usual and image not in extra:
        image = None                                # no run option names it: the launcher attaches the disk itself
    return {"files": files, "always": always, "dirs": dirs if gives_config else [],
            "format": "vfat" if media.get("filesystem") == "vfat" else "iso9660", "label": str(media.get("label") or "config"),
            "exact_label": bool(media.get("label")), "bus": _bus(a), "image": str(image) if image else None,
            "table": "mbr" if media.get("table") == "mbr" else None,
            "names": "rock_ridge" if media.get("names") == "rock_ridge" else None,     # read without Joliet (ASAv, A9)
            # a family whose run options name the disk only when a config is given (`cstart`) gets them with the disk
            "options": extra if image and image not in usual else "",
            "gives_config": gives_config}


def _definition(template, vendor=None):
    try:
        import devdefs, l6d_multivm
        return devdefs.get(l6d_multivm.config_family(template), vendor or "GenuineIntel") or {}
    except Exception:
        return {}


def _fact(d, key):
    """A run fact of a family, from a definition (flat) or from run options in the builders' older shape (options.<key>.value)."""
    v = (d or {}).get(key)
    if v is None:
        v = (((d or {}).get("options") or {}).get(key) or {}).get("value") if isinstance((d or {}).get("options"), dict) else None
    return v


def _text_file(name, text, **more):
    if isinstance(text, bytes):
        return {"name": name, "how": "file", "path": name, "text": "", "b64": base64.b64encode(text).decode(), "argv": [], **more}
    return {"name": name, "how": "file", "path": name, "text": text, "argv": [], **more}


def delivery(template, lab_id, nid, text, on, definition=None):
    """What the device's machine gives node `nid` at its first boot (the launch spec's `day0`), or None. `text` = the
    lab's saved config, `on` = the node boots from it. `config: 1` marks what only an agent that knows config disks of
    device families can give (live.day0_check refuses an older agent with a sentence: never a start without it)."""
    a = methods(template)[0]
    kind, give = a.get("kind"), (text if on and text else None)
    if kind == "config_disk" and (a.get("media") or {}).get("filesystem") != "node_flash":
        plan = disk_plan(template, give, lab_id, nid, definition)
        if not plan:
            return None
        rows = []
        for path, body in sorted(plan["files"].items()):
            row = {"name": re.sub(r"[^A-Za-z0-9._-]", "_", path)[-64:], "how": "disk", "path": path, "argv": []}
            try:
                row["text"] = body.decode("utf-8")
                if "\x00" in row["text"] or not row["text"]:
                    raise UnicodeDecodeError("utf-8", body, 0, 1, "kept as bytes")
            except UnicodeDecodeError:
                row.update(text="", b64=base64.b64encode(body).decode())
            if not body:
                row["empty"] = True
            if path in plan["always"]:
                row["always"] = True
            rows.append(row)
        disk = {"label": plan["label"], "format": plan["format"], "bus": plan["bus"], "boots": "first", "dirs": plan["dirs"],
                **({"exact_label": True} if plan["exact_label"] else {}), **({"image": plan["image"]} if plan["image"] else {}),
                **({"options": plan["options"]} if plan["options"] else {}), **({"table": plan["table"]} if plan.get("table") else {}),
                **({"names": plan["names"]} if plan.get("names") else {})}
        return {"files": rows, "disk": disk, "config": 1}
    if not give:
        return None
    if kind == "config_disk":                     # a file on the device's own flash: put in its folder for the builder that owns that disk
        name = next(iter(a.get("files") or {"config.cfg": 0}))
        return {"files": [_text_file(str(name), give)]}
    if kind in ("console", "dynamips_hypervisor", "iol_nvram"):
        # kept in the device's folder at its first boot: that is how its machine tells a first boot from a later one,
        # and where a builder that reads a start file finds it (IOL: `-c`; Dynamips: its hypervisor's set_config)
        return {"files": [_text_file("startup-config", give, **({"argv": ["-c", "{file}"]} if kind == "iol_nvram" else {}))]}
    if kind == "startup_file":
        return {"files": [_text_file(str(a.get("path") or "startup.vpc"), give, at="workdir")], "config": 1}
    if kind == "netns_commands":
        bad = []
        lines = netns_lines(a, give, bad)
        # a refused line is never sent to run; its text goes beside, for the machine's note to name (nothing silently lost)
        return {"files": [{"name": "network", "how": "netns", "path": "network", "text": "\n".join(lines) + "\n", "argv": [], "always": True,
                           **({"refused": [l[:80] for l in bad[:20]]} if bad else {})}],
                "config": 1} if lines or bad else None
    return None


# A container's network lines: `ip [-4|-6] OBJECT ACTION ...` where every word is one this table names for that object and
# action (an allow-list): a keyword and its value, a flag, the one value the action takes without a keyword, a type that
# names the grammar of the rest of the line (`type vxlan id 42 ...`), or a word that starts it (`peer`, `nexthop`). Every
# value is checked by its kind, and anything else refuses the whole line. Words that reach another namespace, a program, a
# file or an eBPF object (_NN_NEVER) are refused anywhere in a line, even as a value. The agent holds the same rule (launcher.netns_line_ok)
# and is the one that decides. Each line runs
# inside the container's own network namespace, so every interface name it gives is one of the container's. The words run
# are rebuilt with each value behind its keyword, so `ip` never reads a value as a keyword.
_NN_NEVER = r"netns|netnsid|link-netns.*|xdp.*|obj|object|pinned|encap|bpf|exec|batch|-.+"
_NN_VALUE = {
    "if": r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", "label": r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,14}", "num": r"[0-9]{1,10}",
    "mac": r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}", "lft": r"[0-9]{1,10}|forever", "scope": r"global|link|host|site|universe|nowhere|[0-9]{1,3}",
    "table": r"main|local|default|[0-9]{1,10}", "proto": r"static|kernel|boot|dhcp|ra|redirect|[0-9]{1,3}",
    "nud": r"permanent|noarp|reachable|stale|none|delay|probe|failed", "mark": r"[0-9]{1,10}|0x[0-9A-Fa-f]{1,8}(/0x[0-9A-Fa-f]{1,8})?",
    "vlanid": r"[0-9]{1,4}", "vlanproto": r"802\.1Q|802\.1ad", "vni": r"[0-9]{1,8}", "port": r"[0-9]{1,5}", "weight": r"[0-9]{1,3}",
    "ttl": r"[0-9]{1,3}|inherit", "key": r"[0-9]{1,10}|[0-9]{1,3}(\.[0-9]{1,3}){3}", "onoff": r"on|off", "state": r"[0-4]",
    "tunmode": r"gre|ipip|sit|vti", "macvmode": r"private|vepa|bridge|passthru|source", "ipvmode": r"l2|l3|l3s",
    "bondmode": r"balance-rr|active-backup|balance-xor|broadcast|802\.3ad|balance-tlb|balance-alb|[0-6]",
}
_NN_RANGE = {"vlanid": (1, 4094), "vni": (0, 16777215), "port": (1, 65535), "weight": (1, 256), "ttl": (0, 255)}
_NN_ADDR = {"dev": "if", "local": "prefix", "peer": "prefix", "broadcast": "brd", "brd": "brd", "label": "label", "scope": "scope",
            "valid_lft": "lft", "preferred_lft": "lft", "metric": "num"}
_NN_ROUTE = {"to": "net", "via": "addr", "dev": "if", "oif": "if", "src": "addr", "metric": "num", "preference": "num", "priority": "num",
             "table": "table", "proto": "proto", "protocol": "proto", "scope": "scope", "mtu": "num", "advmss": "num"}
_NN_NEXTHOP = {"keys": {"via": "addr", "dev": "if", "weight": "weight"}, "flags": ["onlink"], "repeat": "nexthop"}   # one path of a multipath route
_NN_NEIGH = {"to": "addr", "lladdr": "mac", "dev": "if", "nud": "nud"}
_NN_RULE = {"from": "netall", "to": "netall", "table": "table", "lookup": "table", "priority": "num", "pref": "num", "preference": "num",
            "iif": "if", "oif": "if", "fwmark": "mark"}
_NN_TUNNEL = {"keys": {"remote": "addr", "local": "addr", "ttl": "ttl", "key": "key"}}
_NN_KINDS = {       # `ip link add ... type KIND`: what each kind of link takes after its type
    "bridge": {}, "dummy": {}, "vlan": {"keys": {"id": "vlanid", "protocol": "vlanproto"}},
    "vxlan": {"keys": {"id": "vni", "remote": "addr", "local": "addr", "group": "addr", "dstport": "port", "dev": "if"}},
    "gre": _NN_TUNNEL, "gretap": _NN_TUNNEL, "ip6gre": _NN_TUNNEL, "ipip": _NN_TUNNEL, "sit": _NN_TUNNEL,
    "veth": {"then": {"peer": {"keys": {"name": "if"}}}}, "macvlan": {"keys": {"mode": "macvmode"}}, "ipvlan": {"keys": {"mode": "ipvmode"}},
    "bond": {"keys": {"mode": "bondmode"}},
}
_NN_SLAVE = {"keys": {"cost": "num", "priority": "num", "state": "state", "hairpin": "onoff", "guard": "onoff", "learning": "onoff",
                      "flood": "onoff", "mcast_flood": "onoff", "root_block": "onoff"}}
NETNS_ALLOW = {     # object -> (the shortest start of it `ip` takes, {action: grammar})
    "address": (1, {**{a: {"keys": _NN_ADDR, "flags": ["noprefixroute", "nodad"] if a == "add" else [], "bare": "local"} for a in ("add", "del", "delete")},
                    "flush": {"keys": {"dev": "if", "scope": "scope", "label": "label", "to": "prefix"},
                              "flags": ["primary", "secondary", "permanent", "dynamic"], "bare": "dev"}}),
    "route": (1, {a: {"keys": _NN_ROUTE, "flags": ["onlink"], "bare": "to", **({"then": {"nexthop": _NN_NEXTHOP}} if a in ("add", "replace") else {})}
                  for a in ("add", "del", "delete", "replace")}),
    "rule": (2, {a: {"keys": _NN_RULE, "flags": ["not", "prohibit", "blackhole", "unreachable"]} for a in ("add", "del", "delete")}),
    "neighbor": (1, {a: {"keys": _NN_NEIGH, "flags": ["router"], "bare": "to"} for a in ("add", "del", "delete", "replace")}),
    "neighbour": (6, {a: {"keys": _NN_NEIGH, "flags": ["router"], "bare": "to"} for a in ("add", "del", "delete", "replace")}),
    "link": (1, {"set": {"keys": {"dev": "if", "mtu": "num", "address": "mac", "name": "if", "master": "if"}, "flags": ["up", "down", "nomaster"],
                         "bare": "dev", "type": {"bridge_slave": _NN_SLAVE}},
                 "add": {"keys": {"name": "if", "link": "if", "mtu": "num", "address": "mac"}, "bare": "name", "type": _NN_KINDS},
                 "del": {"keys": {"dev": "if"}, "bare": "dev"}, "delete": {"keys": {"dev": "if"}, "bare": "dev"}}),
    "tunnel": (2, {a: {"keys": {"name": "if", "mode": "tunmode", **_NN_TUNNEL["keys"]}, "bare": "name"} for a in ("add", "del", "change")}),
    "maddress": (1, {a: {"keys": {"address": "mac", "dev": "if"}, "bare": "address"} for a in ("add", "del", "delete")}),
}


def _nn_value(kind, word):
    import ipaddress
    if kind in _NN_VALUE:
        if re.fullmatch(_NN_VALUE[kind], word) is None:
            return False
        lo, hi = _NN_RANGE.get(kind, (None, None))
        return lo is None or not word.isdigit() or lo <= int(word) <= hi
    if kind == "brd" and word in ("+", "-"):
        return True
    if kind in ("net", "netall") and word == ("default" if kind == "net" else "all"):
        return True
    if not re.fullmatch(r"[0-9A-Fa-f:.]{2,45}(/[0-9]{1,3})?", word):
        return False                                           # no zone, no name: an address of the container's own network
    try:
        if kind in ("addr", "brd"):
            ipaddress.ip_address(word)
        elif kind == "prefix":
            ipaddress.ip_interface(word)
        else:
            ipaddress.ip_network(word, strict=False)
        return True
    except ValueError:
        return False


def _nn_parse(args, g, out):
    """The words after `ip OBJECT ACTION` by grammar `g`, rebuilt into `out` -> False at the first word it does not name."""
    keys, flags, bare, seen, i = g.get("keys") or {}, g.get("flags") or [], g.get("bare"), set(), 0
    while i < len(args):
        w = args[i]
        if w in (g.get("then") or {}):                         # the rest of the line is that word's (`peer ...`, `nexthop ...`)
            out.append(w)
            return _nn_parse(args[i + 1:], g["then"][w], out)
        if w == g.get("repeat"):                               # one more of the same (a multipath route's next path)
            out.append(w)
            seen, i = set(), i + 1
            continue
        if w == "type" and g.get("type") and "type" not in seen:   # the rest of the line is that type's
            kind = args[i + 1] if i + 1 < len(args) else None
            if kind not in g["type"]:
                return False
            out += ["type", kind]
            return _nn_parse(args[i + 2:], g["type"][kind], out)
        if w in flags and w not in seen:
            out.append(w)
            seen.add(w)
            i += 1
            continue
        key = w if w in keys else bare                         # a bare value is the action's own (`eth0` of `link set eth0 up`)
        if key is None or key in seen:
            return False
        val = (args[i + 1] if i + 1 < len(args) else None) if key == w else w
        if val is None or not _nn_value(keys[key], val):
            return False
        out += [key, val]
        seen.add(key)
        i += 2 if key == w else 1
    return True


def netns_words(line):
    """A container's saved network line -> the words `ip` is given (each value behind its keyword), or None for a line
    twinax does not run (NETNS_ALLOW)."""
    import shlex
    if len(str(line)) > 400 or "\0" in str(line):
        return None
    try:
        words = shlex.split(str(line))
    except ValueError:
        return None
    if len(words) < 3 or words[0] != "ip":
        return None
    fam = words[1:2] if words[1] in ("-4", "-6") else []
    rest = words[1 + len(fam):]
    if any(re.fullmatch(_NN_NEVER, w) for w in rest):
        return None
    obj = next((o for o, (least, _) in NETNS_ALLOW.items() if len(rest[0]) >= least and o.startswith(rest[0])), None) if rest else None
    if obj is None or len(rest) < 2 or rest[1] not in NETNS_ALLOW[obj][1]:
        return None
    out = ["ip", *fam, obj, rest[1]]
    if not _nn_parse(rest[2:], NETNS_ALLOW[obj][1][rest[1]], out) or len(out) <= len(fam) + 3:
        return None
    return out


def netns_line_ok(line):
    """Is this a line a container's machine runs in the container's network (netns_words)?"""
    return netns_words(line) is not None


def netns_lines(method, text, refused=None):
    """The lines of a container's saved text that run in its network namespace (`ip ...`), as they are; a line that
    is not one twinax runs (netns_line_ok) is left out, and added to `refused` when given."""
    try:
        rx = re.compile(str(method.get("select_lines") or "^ip "))
    except (re.error, OverflowError):
        rx = re.compile("^ip ")
    picked = [l.strip() for l in str(text or "").splitlines() if rx.search(l.strip())]
    if refused is not None:
        refused += [l for l in picked if not netns_line_ok(l)]
    return [l for l in picked if netns_line_ok(l)]


# ---------------------------------------------------------------- IOL: the startup config inside its NVRAM file
def _iolnvram():
    try:
        import iolnvram
    except ImportError:                          # the master's own modules are loaded without the agent's folder on the path
        sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
        import iolnvram
    return iolnvram


def nvram_read(image):
    """The startup config in an IOL NVRAM image -> text, or None when the image holds none (agent/iolnvram.py)."""
    return _iolnvram().nvram_read(image)


def nvram_write(text, size_kb=1024, private=b"", ios=0x0F04):
    """An IOL NVRAM image of `size_kb` KiB holding `text` as the startup config (agent/iolnvram.py)."""
    try:
        return _iolnvram().nvram_write(text, size_kb, private, ios)
    except ValueError as e:
        raise ConfigError(str(e))


# ---------------------------------------------------------------- a console conversation
DRAWS = re.compile(r"\x1b\[(\d{0,4})([CDGJKP@])|\x08|[^\x08\x1b]+|\x1b")


def _drawn(row):
    """One printed row as the screen shows it, the cursor's moves and erasings done: a line typed and taken back again is
    not there any more, one a person moved about in still is (readers 12-15, V3)."""
    if "\x08" not in row and "\x1b" not in row:
        return row
    out, at = [], 0
    for m in DRAWS.finditer(row):
        text, n, what = m.group(0), m.group(1), m.group(2)
        k = int(n or 1)
        if what == "D" or text == "\x08":
            at = max(0, at - k)
        elif what == "C":
            at = min(at + k, 4000)                               # (a device cannot make this one grow)
        elif what == "G":
            at = max(0, min(k, 4000) - 1)
        elif what in ("J", "K"):
            if n in (None, "", "0"):
                del out[at:]
            else:
                out[:at if n == "1" else len(out)] = " " * (at if n == "1" else len(out))
        elif what == "P":
            del out[at:at + k]
        elif what == "@":
            out[at:at] = " " * min(k, max(0, 4000 - len(out)))   # blanks stop at 4000 columns: a device can repeat this for ever (fault 24)
        elif text != "\x1b":
            out.extend(" " * (at - len(out)))
            out[at:at + len(text)] = text
            at += len(text)
    return "".join(out)


def _shown(text):
    return "\n".join(_drawn(row) for row in text.split("\n"))


class Wire:
    """A console's bytes as text: telnet's own words taken out, colours and cursor moves too, line ends made plain.
    `draws`: the cursor moves and erasings on a row are left in, for _drawn."""

    def __init__(self, draws=False):
        self.raw, self.draws = b"", draws
        self.text = codecs.getincrementaldecoder("utf-8")("replace")   # a letter cut between two reads is one letter (Duet B-301)

    def feed(self, data):
        buf, out, i = self.raw + data, bytearray(), 0
        while i < len(buf):
            c = buf[i]
            if c == 0xFF:                                        # telnet: IAC ...
                if i + 1 >= len(buf):
                    break
                cmd = buf[i + 1]
                if cmd == 0xFF:
                    out.append(0xFF)
                    i += 2
                elif cmd in (0xFB, 0xFC, 0xFD, 0xFE):
                    if i + 2 >= len(buf):
                        break
                    i += 3
                elif cmd == 0xFA:                                # a sub-negotiation runs to IAC SE
                    end = buf.find(b"\xff\xf0", i + 2)
                    if end < 0:
                        break
                    i = end + 2
                else:
                    i += 2
            elif c == 0x1B:                                      # an escape sequence, whole or not at all
                m = re.match(rb"\x1b(\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)|[()][0-9A-Za-z]|[=>78cDEHMNOZ])", buf[i:i + 256])
                if m:
                    if self.draws and DRAWS.fullmatch(m.group(0).decode("latin-1")):
                        out.extend(m.group(0))
                    i += m.end()
                elif len(buf) - i < 64:
                    break                                        # its end has not come yet
                else:
                    i += 1
            elif c == 0x00:
                i += 1
            else:
                out.append(c)
                i += 1
        self.raw = buf[i:]
        return self.text.decode(bytes(out))


class SocketLink:
    """A console reached over TCP (the device's console port, the recorder's front, or a member's)."""

    def __init__(self, sock):
        self.sock = sock

    def send(self, data):
        self.sock.sendall(data)

    def recv(self, timeout):
        self.sock.settimeout(max(0.01, timeout))
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return b""
        except OSError as e:
            raise Unreachable(f"the console closed ({e})")
        if not data:
            raise Unreachable("the console closed (the device stopped or restarted)")
        return data

    def close(self):
        with contextlib.suppress(OSError):
            self.sock.close()


class Console:
    """One conversation on a device's console: `buf` is what it printed since the last line was typed and not yet
    matched; `before` what stood in front of the last match. `link` has send(bytes), recv(timeout) -> bytes."""

    def __init__(self, link, clock=time.monotonic):
        self.link, self.clock, self.wire = link, clock, Wire()
        self.buf, self.before, self.last, self.typed, self.seen, self.gone = "", "", "", 0, "", ""
        self.echoed = False                                      # the last `ask` saw its line come back
        self.screen = ""                                         # the recorder's replay of the newest screen (waiting())
        self.cr, self.lf = "", False                             # a line end cut between two reads (_feed)

    def _feed(self, data):
        # a serial port gives its bytes one by one: a line end cut between two reads is still one line end, never a
        # blank row (Duet B-302). A CR at the end waits for what follows it; a CR after a bare LF belongs to that LF
        raw = self.cr + self.wire.feed(data)
        if self.lf and raw.startswith("\r"):
            raw = raw[1:]
        text = raw.rstrip("\r")
        self.cr = raw[len(text):]
        if text:
            self.lf = text.endswith("\n") and not text.endswith("\r\n")
        text = re.sub(r"\r+\n|\n\r", "\n", text).replace("\r", "\n")
        self.buf += text
        self.seen = (self.seen + text)[-4000:]
        return text

    def listen(self, seconds):
        """What the console prints in `seconds`, typing nothing."""
        end, got = self.clock() + seconds, ""
        while True:
            left = end - self.clock()
            if left <= 0:
                return got
            data = self.link.recv(min(left, 0.25))
            if data:
                got += self._feed(data)

    def type(self, text, enter=True):
        """Type one line. What the console printed before it is no longer waited for (it stays in `gone`)."""
        with contextlib.suppress(ConfigError):
            for _ in range(8):                                   # what is already on its way is from before this line
                data = self.link.recv(0.01)
                if not data:
                    break
                self._feed(data)
        self.gone, self.buf, self.last = self.buf, "", text
        raw = text.encode("utf-8")
        if text and all(ord(c) < 0x20 for c in text):            # a control key (Ctrl+Z, Ctrl+D) is typed as it is
            self.link.send(raw)
        else:
            self.link.send(raw + (b"\r" if enter else b""))
        self.typed += 1

    def ask(self, line):
        """Type a line whose answer is kept: its Enter goes only once its echo has come (its last characters: a console echoes
        in the order it was typed). So all that was printed before, a spare prompt of a slow console, an echo a message cut
        in two, is past, and what comes behind is the answer (fault 35). A console that does not echo gets it after ECHO_S."""
        self.type(line, enter=False)
        want, end = "".join(line.split())[-3:], self.clock() + 3 * ECHO_S
        while True:
            self.echoed = "".join(self.buf[-200:].split()).endswith(want)
            data = b"" if self.echoed or self.clock() >= end else self.link.recv(ECHO_S)
            if not data:
                break
            self._feed(data)
        self.gone, self.buf, self.cr, self.lf = self.gone + self.buf, "", "", False
        self.link.send(b"\r")

    def find(self, patterns, timeout, terminal=False):
        """Wait until one of `patterns` shows -> (index, match), nothing taken from `buf` (take() does). The earliest
        match wins. `terminal`: a pattern that ends a line (`...$`, a prompt) counts only as the last thing printed, with
        nothing after it for QUIET_S: the prompt at the end of a long printout, never a line of the printout that looks
        like one. One with nothing but log messages behind it is taken once it stood so for LATE_S; with anything else (a
        little) behind it, when the wait ends."""
        end, late = self.clock() + timeout, None
        while True:
            hit = self._search(patterns, terminal, 0)
            if hit and terminal and str(patterns[hit[0]].pattern).endswith("$"):
                logged, at = self.buf[hit[1].end():].strip(), hit[1].start()
                late = late if logged and late and late[0] == at else (at, self.clock())
                data = self.link.recv(QUIET_S)
                if data:
                    self._feed(data)
                if data and not logged or logged and self.clock() < min(end, late[1] + LATE_S):
                    continue
                if data:                                         # what just came behind the log messages: looked at first
                    hit = self._search(patterns, terminal, 0)
                    if not hit:
                        continue
            if hit:
                return hit
            left = end - self.clock()
            if left <= 0:
                hit = self._search(patterns, terminal, 400) if terminal else None
                if hit:
                    return hit
                raise Silent(self.tail())
            data = self.link.recv(min(left, 0.25))
            if data:
                self._feed(data)

    def _search(self, patterns, terminal, slack):
        best = None
        for i, p in enumerate(patterns):
            if terminal and str(p.pattern).endswith("$"):
                last = None
                for last in p.finditer(self.buf):
                    pass
                rest = self.buf[last.end():] if last is not None else ""
                ok = last is not None and (len(rest) <= slack if slack else not rest.strip() and "\n" not in rest or
                                           0 < len(rest.strip()) <= 8000 and not any(LOG_TEXT.sub("", r).strip() for r in rest.split("\n")))
                m = last if ok else None
            else:
                m = p.search(self.buf)
            if m and (best is None or m.start() < best[1].start()):
                best = (i, m)
        return best

    def take(self, match):
        self.before, self.buf = self.buf[:match.start()], self.buf[match.end():]
        return self.before

    def wait(self, pattern, timeout, terminal=False):
        _, m = self.find([pattern], timeout, terminal)
        self.take(m)
        return m

    def tail(self, n=160):
        """What the console showed last, as a failure sentence may quote it: its prompt only. The rest of that line can
        be the echo of a typed config line holding a secret, and the sentence goes to every viewer (audit 12-13, D2-14)."""
        lines = [l for l in self.seen.split("\n") if l.strip()]
        return shown_part(lines[-1] if lines else "")[-n:]


PROMPT_PART = re.compile(r"\s*[^\s#>$%\]]{0,64}[#>$%\]][ \t]*")


def shown_part(line):
    """A console line as a sentence may show it: a prompt alone as it is, a prompt with text after it cut to the prompt,
    a line without a prompt not at all (it may be any typed line echoed)."""
    m = PROMPT_PART.match(line)
    if not m:
        return "a line that is not a prompt" if line.strip() else ""
    return m.group(0).rstrip() + (" ..." if line[m.end():].strip() else "")


def _rx(text):
    try:
        return re.compile(str(text))
    except (re.error, OverflowError) as e:
        raise ConfigError(f"this family's definition has a pattern that cannot be read ({e})")


def _fill(text, values):
    """A step's text with its {names} filled from the device's settings; one that is not set is said, never guessed."""
    def one(m):
        v = values.get(m.group(1))
        if v is None:
            what = {"node_enable_secret": "the enable secret"}.get(m.group(1), m.group(1).replace("_", " "))
            raise NeedsLogin(f"its settings do not hold {what}, which this step types")
        return str(v)
    return re.sub(r"\{(node_[a-z_]+|path)\}", one, str(text))


def _answer(text, line, prompt):
    """What a console printed behind the Enter of `line`: without the line itself where it was drawn again first, behind its
    prompt (RouterOS at its Enter, IOS behind a message)."""
    m = prompt.strip() and re.match(rf"(?:[^\n]*\n){{0,4}}[^\n]*{re.escape(prompt.strip())} ?{re.escape(line.strip())}[ \t]*(?=\n)", text)
    return text[m.end():] if m else text


def _ports_up(rows):
    """The numbered lines of a config with "no shutdown" at the end of each `interface` block that does not say `shutdown`. A
    running config never prints it, and typed into a new device it adds to one whose ports start shut (Duet B-325)."""
    out, block = [], None                                         # block: the number of the `interface` line we are in

    def close():
        if block and not any(re.fullmatch(r"\s+(no )?shutdown\s*", l) for n, l in out if n >= block):
            out.append((max(n for n, _ in out), " no shutdown"))
    for n, line in rows:
        if block and not line.startswith(" "):
            close()
            block = None
        out.append((n, line))
        if re.match(r"interface \S", line):
            block = n
    close()
    return out


def run_steps(con, steps, values=None, lines=None, step_s=STEP_S, line_s=LINE_S):
    """A method's console steps on an open conversation -> {"captures": {name: (text, match text, typed line, ended by a prompt)},
    "lines": typed config lines, "refused": [the numbers of the first 20 lines the device answered with an error],
    "refused_n": how many it refused in all}. Never a refused line's text: it can hold a password, and the result's
    sentence goes to the lab's activity and every open browser (audit 12-08, M69).
    A step's keys are done in the order they are written: `expect` then `send` waits and types; `send` then `expect`
    types and waits. `send_lines` types the saved config line by line (`line_expect` after each), `capture` keeps what
    was printed up to the step's `expect`. `skip_if`: the step is left out when that shows instead. `optional`: left
    out when the next step's `expect` shows first. `on_error`: when the answer holds `match`, `send` is typed instead.
    `ports_up` (with `send_lines`): see _ports_up.
    `restart_if`: when what the step waited through holds it, Restart is raised: its caller types `restart_send` (the device
    restarts; `restart_wait`: what its boot ends at, its sign-in when not said).
    `not_last` (with `send_lines`): a last line of the config that is not typed (IOS XR's own `end`: before the commit it asks
    whether to keep the changes, and nothing was applied: Duet V-7).
    `refused`: the family's own pattern for a line it did not take, beside the common one (on `send_lines`, per line; on
    an `expect`, in what it waited through, a number in its group counted: Junos's "load complete (2 errors)")."""
    values, out = values or {}, {"captures": {}, "lines": 0, "refused": [], "refused_n": 0}
    steps = [s for s in steps or [] if isinstance(s, dict)]
    sent = ""                                                     # the line a step's own `send` typed last
    shown = typed_at = ""                                         # the last `expect` met; the one `sent` was typed at
    for i, step in enumerate(steps):
        keys = list(step)
        nxt = next((_rx(s["expect"]) for s in steps[i + 1:i + 2] if "expect" in s), None)
        send_first = "send" in step and "expect" in step and keys.index("send") < keys.index("expect")
        if send_first:
            sent, typed_at = _fill(step["send"], values), shown
            (con.ask if "capture" in step else con.type)(sent)
        if "expect" in step:
            rx, terminal = _rx(step["expect"]), "capture" in step
            also = [_rx(step["skip_if"])] if "skip_if" in step and not send_first else []
            if step.get("optional") and nxt is not None and not send_first:
                also.append(nxt)
            try:
                idx, m = con.find([rx] + also + [PASSWORD], step_s, terminal)
                if idx == len(also) + 1 and con.last == "enable" and not PASSWORD.search(str(step["expect"])):
                    con.type(_fill("{node_enable_secret}", values))     # `enable` asked for its secret: the settings' own
                    idx, m = con.find([rx] + also, step_s, terminal)
                elif idx == len(also) + 1:
                    idx, m = con.find([rx] + also, step_s, terminal)
            except Silent as e:
                raise Silent(f"step {i + 1} waited for {str(step['expect'])[:60]!r} and the console showed {str(e)[:120]!r}")
            if also and (idx > 0 or ("skip_if" in step and also[0].search(con.buf))):
                continue                                          # left out: what shows is for the next step
            typed = con.last
            con.take(m)
            if "restart_if" in step and _rx(step["restart_if"]).search(con.before):
                raise Restart(_fill(str(step.get("restart_send") or ""), values), step.get("restart_wait"))
            if "refused" in step:                                 # the family's own word that what was sent was not taken
                for r in _rx(step["refused"]).finditer(con.before + m.group(0)):     # (Junos: "load complete (2 errors)")
                    n = next((int(g) for g in r.groups() if g and g.isdigit()), 1)
                    out["refused_n"] += n
            if "capture" in step:
                before = con.before
                if sent.strip() and typed == sent:
                    before = _answer(before, sent, typed_at)
                    # the line's own row first, for tidy() to leave out: what follows it is its line end (or the rest of a late
                    # echo). With the echo off not even that comes back, and the answer's first row is the config's own
                    ended = con.echoed or sent.strip().endswith(before.split("\n", 1)[0].strip())
                    before = sent.strip() + ("" if ended else "\n") + before
                out["captures"][str(step["capture"])] = (before, m.group(0), typed, str(step["expect"]).endswith("$"))
            shown = m.group(0)
        if send_first:
            continue
        if "send_lines" in step:
            rows = [l.rstrip("\r") for l in str(lines or "").split("\n")]
            while rows and not rows[-1].strip():
                rows.pop()
            if rows and rows[-1].strip() == step.get("not_last"):
                rows.pop()
            rows = list(enumerate(rows, 1))
            total = len(rows)
            if step.get("ports_up"):
                rows = _ports_up(rows)
            lrx = _rx(step["line_expect"]) if "line_expect" in step else None
            own = _rx(step["refused"]) if "refused" in step else None     # and the family's own (audit 12-13, D2-05)
            def note(number, answer):                             # the device's own word that it did not take a line
                if REFUSED_LINE.search(answer) or (own is not None and own.search(answer)):
                    out["refused_n"] += 1                         # every one counts; the first 20 are named, by number
                    if len(out["refused"]) < 20:
                        out["refused"].append(number)
            was = 0
            for n, line in rows:                                  # n: the line's number in the saved config
                con.type(line)
                if was:
                    note(was, con.gone)                           # what it printed after the line before this one
                was = n
                try:
                    if lrx is not None:
                        con.wait(lrx, line_s)
                    else:
                        con.listen(0.05)
                except Silent:
                    raise Silent(f"the device stopped answering at line {n} of {total} of its saved config")
            if rows:
                con.listen(0.3)
                note(was, con.buf)
            out["lines"] += total
        elif "send" in step:
            sent, typed_at = _fill(step["send"], values), shown
            asks = any("capture" in s and list(s)[0] != "send" for s in steps[i + 1:i + 2])
            (con.ask if asks else con.type)(sent)
            err = step.get("on_error")
            if isinstance(err, dict) and nxt is not None:
                _, m = con.find([nxt], step_s, terminal=asks)
                if str(err.get("match") or "\0") in con.buf[:m.start()]:
                    sent = _fill(err.get("send") or "", values)       # the line whose answer a `capture` keeps
                    (con.ask if asks else con.type)(sent)
    return out


SETS_SECRET = re.compile(r"(?i)password is not set|set it now")
# the dialog's own first field ("Enter  Password:" on an ASA): how it is known when found half-way, whatever stood before it
# (an Enter typed into it empties the buffer and the device only asks again: review 3 of 12-07)
SET_FIRST = re.compile(r"(?i)\benter[ \t]+pass(word|code)[^\n:]*:[ \t]*$")
SET_NOTE = "the device had no enable secret and asked for one: it was set to the one in its settings"


def reach(con, targets, creds, method, step_s=STEP_S, wake=True, may_set=False):
    """From whatever the console shows to what the method's first step waits for (`targets`): a login is answered with
    the device's own settings and nothing else; `privilege: enable` types `enable`; a Junos device still in its shell is
    taken to its CLI (`start_from: shell_or_cli`). -> how many `exit`s leave the console as it was found afterwards:
    0 = nothing to undo, 1 = a CLI opened from a shell, 2 = `enable` typed at a prompt it did not log into (leave() types
    `disable`), 3 = a login was typed (leave() signs out). A reach that fails leaves the console itself."""
    creds = creds or {}
    privileged = method.get("privilege") == "enable" or method.get("mode") == "privileged_exec"
    logged, users, passwords, enables, secrets, moved, in_enable, repeated = False, 0, 0, 0, 0, 0, False, False
    dialog = asked = fresh = False                               # the last field seen: the "set your secret" dialog / enable's secret
    if wake and not con.buf.strip():
        waiting(con)
        con.type("")
    end, stuck = con.clock() + step_s, ("", 0)
    skips = 0
    extra = [LOGIN, PASSWORD, NEW_FIELD, CONFIG_MODE, LICENCE] + ([USER_EXEC] if privileged else []) + ([SHELL] if method.get("start_from") == "shell_or_cli" else [])
    try:
        while True:
            try:
                idx, m = con.find(list(targets) + extra, max(0.5, min(15.0, end - con.clock())), terminal=True)
            except Silent as e:
                if con.clock() >= end or con.typed > 40:
                    raise Silent(f"{NO_ANSWER}: its console showed {str(e)[:120]!r}, not the prompt this needs")
                row = _last_line(con.buf).strip()                # another prompt, the same after each Enter: it will not change
                stuck = (row, stuck[1] + 1 if row == stuck[0] else 1) if ANY_PROMPT.search(row) else ("", 0)     # (D2-09)
                if stuck[1] >= 3:
                    raise Busy(f"its console stays at {shown_part(row)!r}, not the prompt this needs: leave that mode on its console first")
                waiting(con)                                         # a question printed meanwhile is never answered by it
                con.type("")                                         # a console that printed nothing new: Enter, once more
                continue
            if idx < len(targets):
                if repeated:                                         # the device took the pair: its secret is set now, and the
                    con.set_secret = True                            # apply's result says so (a change made to the device)
                return 3 if logged else (2 if enables and not moved else min(moved, 1))
            which, shown = extra[idx - len(targets)], con.buf
            if which is CONFIG_MODE:                                 # no Enter takes it out of there, and no word is typed into it
                raise Busy(f"its console is in configuration mode ({shown_part(m.group(0).strip())}): leave that mode there first")
            # the "set your enable password" dialog: said in words, or known by its own fields when found half-way (a read
            # that refused it left it open). Never a login's password field: only where `enable` is this method's way in, and
            # not right after a user name was typed
            # only in a session signed in here, never a person's; no password is typed, so the device stays as it was (A29)
            if logged and skips < 4 and (which is LICENCE or (which is NEW_FIELD and MAY_SKIP.search(shown))):
                skips += 1
                con.type("n" if which is LICENCE else "\x03", enter=False)
                continue
            if which is LICENCE:
                fresh = True                                         # nothing more is typed there, no sign-out word either
                raise Busy(f"its console is waiting for an answer ({m.group(0).strip()[-60:]!r}): finish that on its console first")
            line = m.group(0) if m else shown                        # the prompt itself: a late log line behind it never hides it
            setting = bool(SETS_SECRET.search(shown[-400:])) or (
                privileged and (in_enable or not logged) and bool(SET_FIRST.search(line) or SET_SECRET.search(line)))
            dialog = which is PASSWORD and setting
            asked = which is PASSWORD and in_enable and not dialog
            if dialog:
                in_enable = True
                repeated = False                                     # it asks again: the pair typed before was not taken
            if which is LOGIN:
                if creds.get("user") is None:
                    raise NeedsLogin("its console asks for a login: enter the device's user name and password in its settings")
                if users >= 2 or (users and DENIED.search(shown)):
                    raise NeedsLogin("the device refused the login kept in its settings")
                con.type(str(creds["user"]) + str(method.get("login_suffix") or ""))
                users, logged, in_enable = users + 1, True, False
            elif which is PASSWORD and in_enable:
                if creds.get("enable") is None:
                    raise NeedsLogin("its console asks for the enable secret: enter it in the device's settings")
                if not may_set and setting:
                    # reading a config never changes the device (hard rule; review 12-07): only giving it its saved config,
                    # which the user asked for with their own secret, sets a secret the device has none of yet
                    raise NeedsLogin("the device has no enable secret yet and asks to set one: reading its config never sets it. "
                                     "Set it on its console, or give the device its saved config first")
                if secrets >= 4 or (secrets and not setting):         # a dialog found at its second field: one mismatch, then both
                    raise NeedsLogin("the device did not take the enable secret kept in its settings")
                con.type(str(creds["enable"]))
                secrets += 1
                repeated = setting and bool(SET_SECRET.search(line))  # its second field answered: set once the device takes it
            elif which is NEW_FIELD or (which is PASSWORD and NEW_SECRET.search(line)):
                fresh = True                                         # a first sign-in that asks for a new password (D2-01)
                raise NeedsLogin("the device asks for a new password at its sign-in: set it on its console, then keep it "
                                 "in the device's settings")
            elif which is PASSWORD:
                if creds.get("password") is None:
                    raise NeedsLogin("its console asks for a password: enter the device's user name and password in its settings")
                if passwords >= 1:
                    raise NeedsLogin("the device refused the login kept in its settings")
                con.type(str(creds["password"]))
                passwords, logged = passwords + 1, True
            elif which is USER_EXEC:
                if enables >= 2 or secrets:
                    raise NeedsLogin("the device did not take the enable secret kept in its settings")
                con.type("enable")
                enables, in_enable = enables + 1, True
            else:                                                    # SHELL
                if moved >= 2:
                    raise Silent(f"{NO_ANSWER}: its shell did not open the CLI")
                con.type("cli")
                moved += 1
    except BaseException:                                        # refused or silent after it typed a login or `enable`:
        if not dialog and not fresh:                             # the console is left as it was found all the same (C25);
            with contextlib.suppress(Exception):                 # never in the set-secret dialog: `disable` typed there
                if asked:                                        # became its first field's answer (lanes 12-09, ASAv)
                    # at enable's own secret field no word is typed as its answer either (recheck2): empty Enters until
                    # the device gives up asking; `enable` never took, so only a login is left to undo
                    if unask(con):
                        leave(con, 3 if logged else min(moved, 1), method)
                else:
                    leave(con, 3 if logged else (2 if enables and not moved else min(moved, 1)), method)
        raise


# ---------------------------------------------------------------- a captured config made clean
def ends_itself(method):
    """A printout cut short is known as one: by the family's closing line or its XML frame (tidy), or it is no printout."""
    return method.get("kind") != "console" or bool((method.get("trim") or {}).get("stop_after")) \
        or method.get("format") in ("pfsense_xml", "panos_xml")


# a command that holds free text, to the next sign like the one it opens with (`banner motd ^C`, `#`, a letter alone); EOS
# names none: to `EOF`, a macro: to `@`. IOS writes ^C as that sign whatever the command, so a row with one opens a text
HOLDS_TEXT = re.compile(r"\s*(?:(?:banner(?: [\w-]+)?|aaa authentication (?:banner|fail-message)|menu \S+ (?:title|prompt)|vacant-message|"
                        r"ip (?:admission|auth-proxy) auth-proxy-banner \w+)(?: ?(\^C|[^\w\s])| (\w)$|$)|macro name \S+$|[^\n]*?\s(\^C|\x03))")


def _config_rows(rows, method):
    """The rows without the log messages printed between them (D2-11, faults 28 and 53), whatever time those carry. A row of a
    banner may look just like one: what tells them apart is its place, so nothing is left out of a text a command holds. One
    whose end never comes is read as no text, or no message behind it would go."""
    drop = _rx(method["drop_lines"]) if method.get("drop_lines") else None
    out, at = [], 0
    while at < len(rows):
        row, end = rows[at].rstrip(), at
        if LOG_TEXT.fullmatch(row) or (drop and drop.search(row)):
            at += 1
            continue
        held = HOLDS_TEXT.match(row)
        sign = held and (held[1] or held[2] or held[3])
        if held and not (sign and sign in row[held.end():]):                # (not closed on its own row)
            last = "@" if row.lstrip().startswith("macro") else "EOF"
            end = next((i for i in range(at + 1, len(rows)) if (sign in rows[i] if sign else rows[i].strip() == last)), at)
        out += rows[at:end + 1]
        at = end + 1
    return out


def tidy(capture, method):
    """A capture as the lab keeps it: the typed command's echo and the prompt left out, the method's `trim` and
    `drop_lines` applied, each format's own frame (XML documents whole, Junos's banner lines out)."""
    text, end, typed, by_prompt = capture
    if by_prompt:
        text = text[:text.rfind("\n") + 1]                       # the start of the prompt's own line (`[admin@MikroTik`)
    fmt = str(method.get("format") or "")
    if fmt == "pfsense_xml":
        text += end
        m = re.search(r"(?s)(<\?xml[^>]*>\s*)?<pfsense>.*</pfsense>", text)
        return (m.group(0).strip() + "\n") if m else ""
    if fmt == "panos_xml":
        m = re.search(r"(?s)<config[\s>].*</config>", text)
        return (m.group(0).strip() + "\n") if m else ""
    rows = text.split("\n")
    if typed and rows and typed.strip() and typed.strip() in rows[0]:
        rows = rows[1:]                                           # the echo of the line that asked for it
    rows = _config_rows(rows, method)
    if fmt.startswith("junos"):
        rows = [r for r in rows if not re.fullmatch(r"\{[\w:.-]+\}\s*", r)]
    text = "\n".join(rows)
    trim = method.get("trim") or {}
    if trim.get("start_at"):
        m = _rx(trim["start_at"]).search(text)
        if not m:
            return ""
        text = text[m.start():]
    if trim.get("stop_after"):
        m = None
        for m in _rx(trim["stop_after"]).finditer(text):          # the LAST one: a banner line `end` is not the config's end (fault 25)
            pass
        if not m:                                                 # its end never came: a part was kept as if whole (D2-11)
            raise Silent(f"{NO_ANSWER}: its printout was cut short (its end was not seen): nothing was saved")
        text = text[:m.end()]
    rows = [r.rstrip() for r in text.split("\n")]
    while rows and (not rows[0].strip() or IOS_CHATTER.fullmatch(rows[0])):
        rows.pop(0)                                               # "Building configuration..." is said, not configured
    while rows and not rows[-1].strip():
        rows.pop()
    return ("\n".join(rows) + "\n") if rows else ""


SIGNED_OUT = re.compile(r"(?i)press return|is now available|logout|logged out|connection closed")
SIGN_OUT = {"routeros_script": "/quit", "sros_classic": "logout"}    # the word that ends a session, where it is not `exit`


def unask(con, tries=3):
    """A password field answered with empty Enters until a prompt shows (a device asks three times at most) -> shown."""
    for _ in range(tries):
        con.type("")
        try:
            idx, _ = con.find([ANY_PROMPT, PASSWORD], 3.0, terminal=True)
        except Silent:
            return False
        if idx == 0:
            return True
    return False


def answering(con):
    """Does the console's last line ask for a password or for an answer (a word typed now would be taken as it)?"""
    text = con.buf or con.gone or ""
    return bool(ASKS_SECRET.search(_last_line(text)) or question(text))


def _last_row(text):
    """(The last line a console showed, log messages left out; was Enter typed after it)."""
    ends = 0                                                     # lines ended behind it, but for the log messages' own
    for row in reversed(str(text).split("\n")):
        row = _drawn(row)
        said = LOG_TEXT.sub("", row)
        if said.strip():
            return said, ends > (said != row)                    # a message behind it on its own row: that row's end is the message's
        ends += -1 if row.strip() else 1
    return "", False


def _last_line(text):
    return _last_row(text)[0]


def question(text):
    """The question a console waits at (its answer typed and not entered included), else ""."""
    last, entered = _last_row(text)
    return last if PENDING.search(last) or (ANSWERED.search(last) and not entered) else ""


SCREEN_COLS = 80
# a prompt no line goes on as, its last blank included: a shell that the long line itself opened (`docker run ... bash`)
SHELL_PROMPT = re.compile(r"[\w.-]+@[\w.-]+(?::[~/]\S*[#$]|[>#%]) |\[[\w.-]+@[\w.-]+ [^\]\s]+\][#$] |(?:[~/]\S* [#$]|>>>) ")


def _wrapped(text):
    """The last row joined with the rows above it that are as wide as the screen, one more row at each turn: a line typed
    longer than the screen goes on in a new row (bash: a blank and a lone CR at column 80), and that row alone shows no
    prompt (fault 36)."""
    rows = [_drawn(r) for r in str(text).split("\n")[-40:]]
    at = len(rows) - 1
    while at >= 0 and not LOG_TEXT.sub("", rows[at]).strip():
        at -= 1
    joined = LOG_TEXT.sub("", rows[at]) if at >= 0 else ""
    for i in range(at - 1, -1, -1):
        if len(rows[i]) < SCREEN_COLS:
            return
        joined = rows[i] + joined
        yield joined


def unanswered(text):
    """The last line of what a console showed when it waits for a person (a question, a line typed and not entered), else ""."""
    last, entered = _last_row(text)                              # entered: a command still at work (`show run`, silent yet)
    only = r"(\S{0,80}[>#$%\]]|/[^\n>]{0,60}>)[ \t]*"            # what follows may be the rest of the prompt, or it again:
    half = None if entered else HALF_TYPED.match(last)           # `A:Dut>config>router#`, `R1#R1#`,
    half = half and not re.fullmatch(only, half["typed"])        # `[admin@MikroTik] <SAFE> /ip address>`
    # a line longer than the screen: from the row it began in, which begins with the prompt it was typed at. A last row that
    # begins and ends as that prompt (the same one, or one the line changed: `R1#`, `R1(config)#`) is a fresh prompt below
    # an entered line; anything else is the rest of the line. No looks of a prompt (second reader of fault 36)
    if not half and not entered:
        for row in _wrapped(text):
            h = HALF_TYPED.match(row)
            if h and not re.fullmatch(only, h["typed"]):
                at, now = (p.strip().lstrip("*!").lstrip() for p in (row[:h.start("typed")], last))   # (`*`: changes not saved)
                name = re.match(r"[\w.@:-]{2,}", at)              # the device's own name: `A:vRR>config>router#`, `A:vRR#`
                if not (now[:1] == at[:1] and now[-1:] == at[-1:] or SHELL_PROMPT.fullmatch(last)
                        or name and now.startswith(name[0]) and now[-1:] in (">", "#")):
                    half, last = h, row
                break
    return question(text) or (last if half else "")


def screen(target, lab_id, node):
    """What a console its recorder serves shows now (its newest SCREEN characters): the one look that every place takes
    before it presses Enter there (readers 12-15, Q1-Q3, Q7). A device of this machine: its record, read at once. Another
    machine's: the recorder's replay, read on a connection of its own until nothing more comes. Nothing says that a replay
    is whole: one that did not begin, goes on and on, or stopped at no question and no prompt is never taken for the
    screen, nor one shorter than what that machine last said was printed (V5): the record's end is asked of that machine.
    Not answered either: not known, and said so, whatever part of a replay came (V4). "" = it printed nothing."""
    conrecm, tail = _part("conrecm"), Service()._tail
    here = conrecm.here(lab_id, node, target)
    got = tail(lab_id, node, target)[0] if here else None
    if got is not None:
        return got
    size, n = None if here else conrecm.length(lab_id, node, target), 0
    whole = lambda: size is not None and n >= min(size, REPLAY_BYTES)
    link = SocketLink(socket.create_connection(target, timeout=3))
    try:
        con, got, start, last = Console(link), "", time.monotonic(), None
        con.wire.draws = True
        link.send(conrecm.REPLAY)
        while True:
            now = time.monotonic()
            if last is not None and now - last >= REPLAY_QUIET_S:
                if here:
                    return _shown(got)
                break              # another machine's: its record's end is asked however whole the replay looks (the length it
                                   # last reported may be seconds old: the replay may have paused behind an old prompt)
            if now - start >= (REPLAY_S if last is None and not here else REPLAY_MAX_S):
                break
            data = link.recv(0.1)
            n += len(data) - data.count(b"\xff\xff")             # (telnet sends a 0xff twice)
            text = con._feed(data)
            if text:
                got, last = (got + text)[-SCREEN:], time.monotonic()
        end, answered = (None, True) if here else tail(lab_id, node, target)
        if end is None and last is None and not here:            # no record kept there: a replay may still come
            end = con.listen(REPLAY_MAX_S - REPLAY_S) or None
        if end is None and not whole() and (not answered if got else conrecm.lab_records(lab_id)):   # neither came, or a part
            raise Unreachable(f"{NO_ANSWER}: what its console shows could not be read")
        return _shown(got if end is None else end)
    finally:
        link.close()


def waiting(con):
    """Refuse before the first key when the console waits for a person: a question pending (`[confirm]`, `[yes/no]:`, a
    default in brackets), or a line typed and not entered. Seen in what the device's recorder replays (`con.screen`, its
    newest bytes) and in what it printed since this conversation opened. Nothing shown: nothing pending was seen."""
    last = unanswered((con.screen or "") + (con.buf or ""))
    if last:
        raise Busy(f"its console is waiting for an answer or holds a line not yet entered ({last.strip()[-60:]!r}): "
                   "finish that on its console first")


def leave(con, depth, method=None):
    """The console left as it was found: a conversation that signed in signs out again (`exit`, once more while a
    prompt still shows: a CLI opened from a shell), one that only opened a CLI from a shell closes it."""
    word = SIGN_OUT.get(str((method or {}).get("format") or ""), "exit")
    if depth == 2:                                               # only `enable` was typed: back to the user prompt (C25)
        with contextlib.suppress(ConfigError):
            if not answering(con):
                con.type("disable")
                con.find([ANY_PROMPT], 3.0, terminal=True)
        return
    with contextlib.suppress(ConfigError):
        for n in range(3 if depth else 0):
            if answering(con) or LOGIN.search(_last_line(con.buf or con.gone or "")):
                return                                           # its word would be a field's answer (a password, a user
                                                                 # name: one more failed login each time; D2-12): left as it is
            con.type(word)
            try:
                idx, _ = con.find([LOGIN, SIGNED_OUT, ANY_PROMPT], 3.0, terminal=True)
            except Silent:
                return
            if idx < 2 or n + 1 >= depth:
                return


def read_running(con, method, creds, step_s=STEP_S):
    """A device's running config over an open console, by its family's export steps -> text."""
    steps = [s for s in method.get("steps") or [] if isinstance(s, dict)]
    first = next((s for s in steps if "expect" in s), None)
    if not steps or first is None:
        raise ConfigError(NO_METHOD)
    asks = method.get("access") == "node_settings" or bool(method.get("mode"))
    step_s = min(step_s, READ_S)
    depth = reach(con, [_rx(first["expect"])], creds if asks else {}, method, min(step_s, REACH_S))
    try:
        got = run_steps(con, steps, {"node_enable_secret": (creds or {}).get("enable")}, None, step_s)
    except BaseException:
        # the console goes back to where it was found whatever became of the read: a paging prompt or a timeout
        # half-way left it signed in, in enable mode, for whoever opened it next (audit 12-08, M68)
        try:
            leave(con, depth, method)
        except Exception as e:
            log.warning("a config read failed and its console could not be left as it was found: %s", e)
        raise
    if depth == 0 and method.get("restore"):                     # the console was found signed in: someone's own session gets
        try:                                                     # its settings back (PAN-OS's XML output; audit 12-13, D2-13)
            run_steps(con, [s for s in method["restore"] if isinstance(s, dict)], None, None, step_s)
        except ConfigError as e:
            log.info("a read's session settings were not put back: %s", e)
    leave(con, depth, method)
    cap = got["captures"].get("running_config") or next(iter(got["captures"].values()), None)
    text = tidy(cap, method) if cap else ""
    if not text.strip():
        raise Silent(f"{NO_ANSWER}: it printed no configuration")
    rows = [r for r in text.split("\n") if r.strip()]
    if len(rows) <= 4 and REFUSED_READ.search(text):
        raise NeedsLogin(f"the device did not show its configuration ({rows[0].strip()[:80]!r}): nothing was saved (use a login that may read it)")
    if method.get("reject_redacted") and REDACTED.search(text):
        raise NeedsLogin("the device hid its secrets from this login: nothing was saved (use a login that may read them)")
    return text


VPCS_FIELD = re.compile(r"(?m)^([A-Z][A-Z /-]*?)\s*:\s*(.*?)\s*$")


def vpcs_from_show(text, name=""):
    """A VPCS start file from what `show ip` prints (name, address, gateway, DNS, DHCP): for a VPCS whose own save is on
    another machine. Only what it shows is in it."""
    f = {k.strip(): v for k, v in VPCS_FIELD.findall(text)}
    rows = []
    if f.get("NAME"):
        rows.append("set pcname " + (re.sub(r"\[\d+\]$", "", f["NAME"]) or name))
    ip, gw = f.get("IP/MASK") or "", f.get("GATEWAY") or ""
    if f.get("DHCP SERVER") or f.get("DHCP LEASE"):
        rows.append("ip dhcp")
    elif ip and not ip.startswith("0.0.0.0"):
        rows.append(f"ip {ip}" + (f" {gw}" if gw and gw not in ("0.0.0.0", "255.255.255.255") else ""))
    dns = (f.get("DNS") or "").split()
    if dns and not (f.get("DHCP SERVER") or f.get("DHCP LEASE")):
        rows.append("ip dns " + " ".join(dns[:2]))
    return ("\n".join(rows) + "\n") if rows else ""


# ---------------------------------------------------------------- the doors to the rest of twinax
def _part(name):
    """A module of the running service (core, engine, live, auto, cluster, conrecm), as the service loaded it. Never
    loaded from here: this module is also read where no service runs (tests, tools), and loading the service's own
    modules there would start parts of it."""
    import sys
    m = sys.modules.get(name)
    if m is None and name == "core":
        m = getattr(sys.modules.get("live"), "core", None)
    if m is None:
        raise ConfigError(f"the service's {name} part is not running here")
    return m


class Service:
    """Every other part of twinax this module stands on, reached when first needed (tests put their own in its place)."""
    state_file = None

    def lab(self, rel):
        return _part("engine").get(_part("core").LABS + rel)

    def rel_of(self, lab_id):
        return _part("core").lab_paths({lab_id}).get(lab_id)

    def running(self, lab, tenant):
        """The node numbers of this lab that run now, on any machine."""
        live = _part("live")
        return {int(n) for n in live.remote_running(lab)}

    def tenant(self, lab_id, node):
        t = _part("core").tenant_of(lab_id, node)
        return 0 if t is None else int(t)

    def settings(self, lab_id, node):
        """What the user saved for this device's console: {"user", "password", "enable", "licence"}, each None when not
        set. Kept with the lab's other settings (auto.py's file, never world-readable)."""
        auto = _part("auto")
        d = (auto.load(f"{auto.LABDIR}/{lab_id}.json").get("push") or {}).get(str(int(node))) or {}
        return {"user": d.get("user"), "password": d.get("password"), "enable": d.get("enable"), "licence": d.get("licence")}

    def timeout(self, lab):
        """How long a device's config work may take in this lab, in seconds: the lab's own script timeout (its details;
        l6f_labmeta.script_timeout, 300 where the lab sets none). It bounds each wait of a conversation and how long a
        booting device is waited for."""
        try:
            import l6f_labmeta
            v = float(l6f_labmeta.script_timeout(lab.tree))
            return max(30.0, v) if v else STEP_S          # 0 made every wait end before its first read (audit 12-13, D2-09)
        except Exception:
            return STEP_S

    @contextlib.contextmanager
    def console(self, lab_id, node, tenant):
        """One conversation on the device's console, wherever it runs, holding the console's one lock (core.console_lock):
        readiness checks, pushes and commands never overlap with it."""
        core = _part("core")
        cl, rt = core._remote_node(lab_id, node)
        if cl and rt and rt.get("reason"):
            raise Unreachable(f"{NO_ANSWER}: {rt['reason']}")
        target = (rt["host"], rt["port"]) if cl and rt else None
        lock = core.console_lock(tenant, node, target, lab_id)
        if not lock.acquire(timeout=60):
            raise Unreachable(f"{NO_ANSWER}: its console is in use")
        link = None
        try:
            try:
                s = socket.create_connection(target or ("127.0.0.1", core.console_dial(tenant, node, lab_id)), timeout=3)
                if s.getsockname()[:2] == s.getpeername()[:2]:   # nobody listens and the dial reached itself (core._console_io)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    s.close()
                    raise ConnectionRefusedError("nothing listens on that console yet")
            except OSError as e:
                raise Unreachable(f"{NO_ANSWER}: its console is not reachable ({e})")
            link = SocketLink(s)
            con = Console(link)
            try:                                                 # what the screen shows now, before a key is typed (D2-07)
                served = _part("conrecm").served(lab_id, node, s.getpeername()[:2])
            except ConfigError:
                served = False
            if served:
                try:
                    con.screen = screen(s.getpeername()[:2], lab_id, node)
                except OSError as e:
                    raise Unreachable(f"{NO_ANSWER}: its console is not reachable ({e})")
            yield con
        finally:
            if link is not None:
                link.close()
            lock.release()

    def record(self, lab_id, node):
        """The end of the console record of the device's current boot (its newest SCREEN bytes, text), or None when it is
        not recorded, or not all of it. A record is read by pages from its start: the first page of a long one is its
        oldest text, and a question was judged by that (readers 12-15, Q1)."""
        return self._tail(lab_id, node)[0]

    def running_record(self, lab_id, node):
        """record() of a boot that runs now, or None: a stopped device's last boot (ended) is not what its console shows
        at its next start (a boot loader's prompt it was stopped at must never be answered in the new boot)."""
        return self._tail(lab_id, node, running=True)[0]

    def _tail(self, lab_id, node, target=None, running=False):
        """(record(), did its machine answer): of the machine whose console `target` is, else of the one it is placed on."""
        try:
            from conrec import GAP
            read, boot, at = _part("conrecm").read, None, 0
            for _ in range(5):
                r = read(lab_id, int(node), boot=boot, offset=at, limit=2 * SCREEN, target=target)
                if not isinstance(r, dict) or "missing" in r:
                    return None, False
                row = next((b for b in r.get("info") or [] if b.get("n") == r.get("boot")), {})
                if row.get("off") or row.get("lost") or running and row.get("ended") is not None:
                    return None, True                            # recording off, bytes that could not be written, or a boot over
                data = r.get("data")
                if isinstance(data, str):                        # a member's answer travels as base64
                    data = base64.b64decode(data)
                dropped = int(row.get("dropped") or 0)           # a line in the record stands for what was dropped
                boot, size = r.get("boot"), int(row.get("bytes") or 0) - dropped + (len(GAP) if dropped else 0)
                # its end: nothing more to read, and (but for a telnet word cut in two) all that was printed is in it
                if len(data or b"") < SCREEN * 3 // 2 and int(r.get("next") or 0) >= size - 3:
                    text = re.sub(r"\r+\n|\n\r", "\n", Wire(draws=True).feed(bytes(data or b""))).replace("\r", "\n")
                    return _shown(text[-SCREEN:]), True
                at = max(0, size - SCREEN)
                time.sleep(0.01)                                 # the recorder writes a moment after it prints
            return None, False
        except Exception:
            return None, False

    def folder(self, lab_id, node):
        """The device's own folder when it is on this server (its agent's), else None. A folder left here by a device
        that was then pinned or moved to a member is not its current one: what that member holds is (second pass 12-08,
        P-24). The one rule of where a device's files are (snapshots.on_member: placement, holders, keepers)."""
        try:
            d = _part("live").agent_dir(lab_id, node)
            if not os.path.isdir(d):
                return None
            import sys
            snaps = sys.modules.get("snapshots")            # loaded by the service; never loaded from here (see _part)
            if snaps is not None and snaps.on_member(lab_id, int(node)):
                return None
            return d
        except Exception:
            return None

    def machine_config(self, lab_id, node):
        """A device's saved config read from its own files by the machine that holds them (the agent's `config`
        request, cluster.Controller.config_read: a Dynamips router's NVRAM, running or stopped) -> text. The same for
        this server's own agent and for any member. ConfigError says why not."""
        cl = _part("live")._cluster()
        if not cl:
            raise NotRunning("the device is not running, and no machine holds what it saved")
        mid = cl.member_of(lab_id, int(node)) or next(iter(cl.CTL.holders(lab_id, int(node))), None)
        if not mid:                    # stopped and placed automatically: no placement, no holder, only the record of the
            kept_on = getattr(getattr(cl.CTL, "desired", None), "kept_on", None)    # stop that kept its files (helper 18)
            kept = kept_on(lab_id, int(node)) if kept_on else {}
            mid = max(kept, key=lambda k: (kept[k], k)) if kept else None   # the newest stop's machine
        if not mid:
            raise NotRunning("the device is not running, and no machine holds what it saved")
        got = cl.CTL.config_read(mid, lab_id, int(node))
        if "missing" in got:
            raise Unreachable(str(got["missing"]))
        if "nvram" in got:                                  # an IOL device stopped on that machine (audit 12-08, M23)
            got = {"config": nvram_read(got["nvram"]) or ""}
        if not str(got.get("config") or "").strip():
            raise Unreachable("the device has saved no configuration yet")
        return got["config"] if got["config"].endswith("\n") else got["config"] + "\n"

    def own_day0(self, lab, nd):
        """Does the node's device type give its saved config by day-0 files of its own (day0files, a `lab_config` file)?
        Then those, not its family's method, gave it at its first boot (live.day0_delivery), and nothing is typed in after
        it: one way per device. Files that carry no lab config (VyOS's cloud-init sets only its host name) leave the saved
        config to the family's method (audit 12-13, D2-16: a VyOS router came up with its host name only)."""
        try:
            import day0files                                      # standard library only; the type store is the service's
            et = _part("enginetypes")
            return any(f.get("lab_config") for f in day0files.declared(et.devtypes.type_of(et.STORE, nd)))
        except Exception:
            return False

    def emit(self, lab_id, payload):
        """A note on the lab (the device's popup and the activity list show it)."""
        try:
            rel = self.rel_of(lab_id)
            if rel:
                self.lab(rel).emit(payload, "engine")
        except Exception:
            log.exception("a config note was not said for %s", lab_id)

    def _state_path(self):
        if self.state_file:
            return self.state_file
        return os.path.join(_part("core").DATA, "engine", "configs-applied.json")

    def state(self):
        try:
            with open(self._state_path()) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def state_put(self, d):
        p = self._state_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = f"{p}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, p)


def _span(seconds):
    return f"{int(seconds // 60)} minutes" if seconds >= 120 else f"{int(seconds)} seconds"


def _sentence(e):
    return str(e) or {"no_answer": NO_ANSWER, "login": "its console asks for a login"}.get(getattr(e, "result", ""), "it could not be done")


class Runner:
    def __init__(self, doors=None, sleep=time.sleep, clock=time.monotonic):
        self.d, self.sleep, self.clock = doors or Service(), sleep, clock
        self._lock, self._busy, self._boots = threading.Lock(), {}, {}    # key -> the boot a thread serves; key -> the device's last boot
        self._job = threading.local()                                     # (key, boot) of the after-boot thread running here
        self._watched = {}                                                # key -> the number of its newest start (loader watch)

    # ------------------------------------------------------------ export
    def export(self, rel, nodes=None, tenant=0, by="engine"):
        """Running configs kept as the lab's saved configs: `nodes` (numbers) or every device of the lab ->
        {"results": [{node, name, result, reason?, bytes?}], "exported": n}. result: "exported", "no_method" (no export
        method for this family), "no_answer" (device did not answer), "not_running", "login", "failed". Each device's
        text is kept as soon as it is read: one that does not answer costs only itself."""
        import unl
        lab = self.d.lab(rel)
        _refuse_locked(lab)                   # it writes the lab's saved configs: never on a locked lab (review D18)
        view = unl.view(lab.tree)
        lab_id = view.get("id") or lab.tree.getroot().get("id")
        ids = sorted(view["nodes"]) if nodes is None else [int(n) for n in nodes]
        up = self.d.running(lab, tenant)
        step_s = self.d.timeout(lab)
        out, lock = [], threading.Lock()

        def one(nid):
            node = view["nodes"].get(nid)
            row = {"node": nid, "name": (node or {}).get("name") or f"node{nid}"}
            if node is None:
                return {**row, "result": "failed", "reason": "no such device in this lab"}
            method = methods(node.get("template"))[1]
            if method.get("kind") in (None, "none"):
                return {**row, "result": "no_method", "reason": NO_METHOD}
            who = _identity(node)
            try:
                read = lambda: self._read(lab_id, nid, node, method, nid in up, tenant, step_s, bool(saved(lab.tree, nid)))
                text, note = read()
                if not ends_itself(method):
                    # nothing in this family's printout says that it is whole: one that someone broke off on the shared
                    # console was kept as if it was (D2-11, D-N4). Read again, and the longer is kept. Always: one longer than
                    # the config kept before may still be a part of a config that has grown since (fault 52)
                    before = saved(lab.tree, nid) or ""
                    try:
                        again = read()[0]
                        if again != text:                          # one of them is a part or has something typed in it (fault 28)
                            note = "two reads of it differ, the longer is kept: check that it is whole"
                        text = max(text, again, key=len)
                    except (ConfigError, OSError):                # the second read only checks the first: what was read is kept
                        note = "it could not be read a second time: check that it is whole"
                    few = lambda t: sum(1 for r in t.splitlines() if r.strip())
                    if few(text) <= 2 and few(before) >= 10:     # a message, or a blank device: never over a config (Duet B-323)
                        raise ConfigError(f"it printed {few(text)} line{'s' if few(text) > 1 else ''} where the config kept before has "
                                          f"{few(before)}: nothing was saved (to keep it, clear the saved config first)")
                    if len(text) * 2 < len(before):
                        note = (f"much shorter than the config kept before ({len(text.splitlines())} lines, it was "
                                f"{len(before.splitlines())}): check that it is whole")

                def same(tree):                                  # checked under the lab's own lock, with the write: the
                    now = unl.view(tree)["nodes"].get(nid)        # device read is still this number's (Codex part 3, A21:
                    if now is None or _identity(now) != who:      # deleted meanwhile and another put at its number, the old
                        raise ConfigError(                       # text became the new device's saved config)
                            "the device was deleted or replaced while its config was read: nothing was saved")
                with lock:                                        # one lab edit at a time: each device's text as it comes
                    lab.apply({"op": "set_config", "node": nid, "config": text}, by, check=same)
                return {**row, "result": "exported", "reason": f"{EXPORTED}: {note}" if note else EXPORTED, "bytes": len(text.encode("utf-8"))}
            except ConfigError as e:
                return {**row, "result": e.result, "reason": _sentence(e)}
            except Exception as e:                                # one device's fault is its own line, never the whole export's
                log.exception("export of %s node %s", rel, nid)
                return {**row, "result": "failed", "reason": UNEXPECTED}       # the class and text in the log (C1-06)

        todo = list(ids)
        workers = [threading.Thread(target=lambda: self._drain(todo, lock, one, out), daemon=True, name="config-export")
                   for _ in range(min(8, len(todo)))]             # consoles are slow and apart: several devices at once
        for t in workers:
            t.start()
        for t in workers:
            t.join()
        out.sort(key=lambda r: r["node"])
        done = {"results": out, "exported": sum(1 for r in out if r["result"] == "exported"), "asked": len(ids)}
        if done["exported"] and callable(getattr(lab, "flush", None)):
            try:
                lab.flush()                                       # in the lab file before the answer: whoever reads it next reads these
            except OSError as e:
                log.warning("exported configs not written to the lab file %s: %s", rel, e)
                done["warning"] = "the configs read were not written to the lab file" + (f" ({e.strerror.lower()})" if e.strerror else "")
        return done

    @staticmethod
    def _drain(todo, lock, one, out):
        while True:
            with lock:
                if not todo:
                    return
                nid = todo.pop(0)
            r = one(nid)
            with lock:
                out.append(r)

    def _read(self, lab_id, nid, node, method, running, tenant, step_s, kept=False):
        """One device's config by its family's export method -> (text, a note for the result or None). `kept`: the lab
        already has a saved config for it."""
        kind = method.get("kind")
        if kind == "iol_nvram":
            if running and isinstance(method.get("running"), dict):
                return self._console_read(lab_id, nid, method["running"], tenant, step_s), None
            return self._nvram(lab_id, nid, node, method), None
        if kind == "console" and isinstance(method.get("saved"), dict):
            # a Dynamips router: its running config over the console; stopped, or with a console that does not answer,
            # what it last saved, read out of its NVRAM by the machine that holds it
            first = None
            if running:
                try:
                    return self._console_read(lab_id, nid, method, tenant, step_s), None
                except ConfigError as e:
                    if kept:                      # its last `write memory` may be older than the config the lab keeps: say why, keep that (fault 26)
                        raise
                    first = e
            try:
                text = self.d.machine_config(lab_id, nid)
            except ConfigError as e:
                raise first or e
            return text, "what it last saved (write memory)" + (f"; its console: {_sentence(first)}" if first else ", it is not running")
        if not running:
            raise NotRunning("the device is not running")
        if kind == "console_file":
            return self._vpcs(lab_id, nid, node, method, tenant, step_s), None
        if kind == "console":
            return self._console_read(lab_id, nid, method, tenant, step_s), None
        raise ConfigError(NO_METHOD)

    def _console_read(self, lab_id, nid, method, tenant, step_s):
        with self.d.console(lab_id, nid, tenant) as con:
            return read_running(con, method, self.d.settings(lab_id, nid), step_s)

    def _nvram(self, lab_id, nid, node, method):
        folder = self.d.folder(lab_id, nid)
        if not folder:                                      # its files are on another machine: that one reads its NVRAM
            return self.d.machine_config(lab_id, nid)
        names = sorted(n for n in os.listdir(folder) if n.startswith("nvram_"))
        for name in names:
            with open(os.path.join(folder, name), "rb") as f:
                text = nvram_read(f.read(MAX_CONFIG * 2))
            if text and text.strip():
                return text if text.endswith("\n") else text + "\n"
        raise NotRunning("the device is not running" + (", and its NVRAM holds no config twinax can read (never saved, or kept compressed)" if names
                                                         else " and has saved nothing yet") + ": start it, and its running config is read from its console")

    def _vpcs(self, lab_id, nid, node, method, tenant, step_s):
        prompt = re.compile(r"(?m)^[^\n]*> ?$")
        folder = self.d.folder(lab_id, nid)
        name = f"twinax-export-{os.getpid()}-{threading.get_ident() & 0xFFFF}.vpc"
        with self.d.console(lab_id, nid, tenant) as con:
            waiting(con)
            con.type("")
            con.wait(prompt, min(step_s, 15))
            if folder:
                con.type(str(method.get("command") or "save {path}").replace("{path}", name))
                con.wait(prompt, min(step_s, 30))
            else:
                con.type("show ip")
                con.wait(prompt, min(step_s, 15))
                shown = con.before
        if not folder:
            text = vpcs_from_show(shown, node.get("name") or "")
            if not text:
                raise Silent(f"{NO_ANSWER}: it showed no address settings")
            return text
        path = os.path.join(folder, name)
        try:
            for _ in range(50):                                   # its save is written a moment after its prompt
                if os.path.exists(path):
                    break
                self.sleep(0.1)
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            raise Silent(f"{NO_ANSWER}: its save was not written")
        finally:
            with contextlib.suppress(OSError):
                os.remove(path)
        if not text.strip():
            raise Silent(f"{NO_ANSWER}: its save was empty")
        return text if text.endswith("\n") else text + "\n"

    # ------------------------------------------------------------ a saved config given after the boot
    def booted(self, lab_id, node, machine, d0):
        """A machine's word on a device's day-0 files at a start (live.day0_seen). Every word names the device's current
        boot: a thread still serving an older boot gives up at its next look (_still) and never types into the new one.
        `applied` at a first boot starts what the family still needs once the device is up (its console steps; the look
        for a config disk's "taken" line), once per boot, remembered across a restart of this service. Work of a boot
        that a restart of this service cut short is started again for that boot; when it cannot be any more (the device
        started again since, without a first boot), a `failed` day0 note says so: never left as given. -> the thread
        started, or None."""
        if not isinstance(d0, dict) or d0.get("boot") is None:
            return None
        try:
            if not self.d.rel_of(lab_id):
                return None                                       # a lab this service does not know: nothing to give
        except Exception:
            return None
        key, boot = f"{lab_id}/{int(node)}", str(d0.get("boot"))
        first = d0.get("result") == "applied"
        cut = False
        with self._lock:
            self._boots[key] = boot
            if first and "not booted" in str(d0.get("reason") or ""):
                return None                                       # a start under way: its own word follows once it boots
            st = self.d.state()
            was = st.get(key) or {}
            if was.get("boot") == boot and (was.get("result") != "started" or self._busy.get(key) == boot):
                return None                                       # this boot is served, or being served
            if was.get("result") == "started" and not first:      # an older boot's work never ended (cut by a restart of the
                cut, st[key] = True, {**was, "result": "failed", "at": int(time.time())}       # device or of this service)
            elif first:
                st[key] = {"boot": boot, "result": "started", "at": int(time.time())}
                self._busy[key] = boot                            # an older boot's thread gives up: _still
            else:
                return None
            try:
                self.d.state_put({k: v for k, v in st.items() if time.time() - (v.get("at") or 0) < 90 * 86400})
            except OSError:
                log.exception("the config state file could not be written")
        if cut:
            self.d.emit(lab_id, {"op": "day0", "node": int(node), "result": "failed", "machine": machine, "way": "console",
                                 "reason": "its saved config was not given: it started again before that was done. "
                                           "Wipe the device and start it to give it its saved config"})
            return None
        t = threading.Thread(target=self._after, args=(lab_id, int(node), machine, key, boot), daemon=True, name="config-apply")
        t.start()
        return t

    def _loader_rule(self, lab_id, node):
        """The `loader` part of the device's family definition (devdefs.loader_method), its patterns read, or None: none,
        or one that cannot be used (a part missing, a pattern that does not compile: an admin's own file), said in the log."""
        try:
            import unl, devdefs, l6d_multivm
            nd = unl.view(self.d.lab(self.d.rel_of(lab_id)).tree)["nodes"].get(int(node)) or {}
            rule = devdefs.loader_method(l6d_multivm.config_family(nd.get("template")))
        except Exception:
            return None
        if not rule:
            return None
        try:
            if not all(isinstance(rule.get(k), str) and rule[k] for k in ("prompt", "list", "file", "boot")):
                raise ConfigError("it lacks prompt, list, file or boot")
            return {**rule, "prompt": _rx(rule["prompt"]), "file": _rx(rule["file"])}
        except ConfigError as e:
            log.warning("the boot loader part of %s is not used: %s", nd.get("template"), e)
            return None

    def started(self, lab_id, node):
        """A start of the device through twinax (live.power: a start or a reload, whoever asked; with or without a saved
        config): a family with a `loader` part has its boot loader watched for this start (_at_loader). -> the thread, or
        None. A newer start ends the older one's watch. Not a reboot typed inside the device: that one it boots itself,
        as on its hardware."""
        rule = self._loader_rule(lab_id, node)
        if not rule:
            return None
        key = f"{lab_id}/{int(node)}"
        with self._lock:
            gen = self._watched[key] = self._watched.get(key, 0) + 1
        t = threading.Thread(target=self._at_loader, args=(lab_id, int(node), key, gen, rule), daemon=True, name="boot-loader")
        t.start()
        return t

    def _at_loader(self, lab_id, node, key, gen, rule):
        """A family whose device can stop at its boot loader (NX-OS 9000v started from a config that names no system
        image: `loader >`, G step 5 finding 2). The running boot's console record is read, nothing typed, until the device
        stands at the loader's `prompt` (then `list` is typed and the one system image the listing names, `file`, is
        booted with `boot`), shows a login, or LOADER_S pass, or a newer start replaces this one. A listing with no image,
        or with more than one, is said and nothing is booted: a guess could boot the wrong one. Once per start."""
        newer = lambda: self._watched.get(key) != gen
        try:
            prompt, image = rule["prompt"], rule["file"]
            for _ in range(int(LOADER_S / LOOK_S)):            # looks, not the clock: it ends whatever the time does
                if newer():
                    return
                tail = "\n".join((self.d.running_record(lab_id, node) or "").split("\n")[-4:])
                if prompt.search(tail):
                    break
                if LOGIN.search(tail):
                    return
                self.sleep(LOOK_S)
            else:
                return
            with self.d.console(lab_id, node, self.d.tenant(lab_id, node)) as con:
                if newer():
                    return
                con.ask(rule["list"])
                try:
                    con.wait(prompt, LINE_S, terminal=True)
                except Silent:
                    raise ConfigError("the loader did not answer the listing of its flash; boot its system image on its "
                                      "console") from None
                found = sorted(set(image.findall(con.before)))
                if len(found) != 1:
                    raise ConfigError(f"its flash lists {len(found) or 'no'} system image"
                                      f"{'s' if len(found) != 1 else ''}{': ' + ', '.join(found) if found else ''}; "
                                      f"boot one on its console")
                con.type(rule["boot"].replace("{file}", found[0]))
            self.d.emit(lab_id, {"op": "boot_loader", "node": int(node), "result": "booted", "file": found[0]})
        except ConfigError as e:
            self.d.emit(lab_id, {"op": "boot_loader", "node": int(node), "result": "failed", "reason": str(e)[:300]})
        except Exception:
            log.exception("boot loader of %s/%s", lab_id, node)

    def _still(self):
        """In an after-boot thread: raises Superseded once the device's current boot is no longer the one it serves."""
        job = getattr(self._job, "v", None)
        if job and self._boots.get(job[0]) != job[1]:
            raise Superseded(job[0])

    def _after(self, lab_id, node, machine, key, boot):
        self._job.v = (key, boot)
        try:
            r = self.after_boot(lab_id, node)
        except Superseded:
            r = None
        except Exception as e:
            log.exception("saved config of %s/%s after its boot", lab_id, node)
            r = {"result": "failed", "reason": UNEXPECTED}
        finally:
            self._job.v = None
            with self._lock:
                if self._busy.get(key) == boot:
                    del self._busy[key]
        with self._lock:
            if self._boots.get(key) != boot:
                return                                            # a newer boot came: booted() said what becomes of this one
            with contextlib.suppress(OSError):
                st = self.d.state()
                st[key] = {"boot": boot, "result": (r or {}).get("result") or "none", "at": int(time.time())}
                self.d.state_put(st)
        if r:
            self.d.emit(lab_id, {"op": "day0", "node": int(node), "result": r["result"], "machine": machine, "way": r.get("way") or "console",
                                 **({"reason": r["reason"]} if r.get("reason") else {})})

    def after_boot(self, lab_id, node, tenant=None):
        """What a first boot still needs once the device is up -> {"result": "applied"|"failed", "reason", "way"} or
        None (nothing to do for this family, or the node boots from scratch)."""
        got = self._now(lab_id, node)
        if got is None:
            return None
        lab, nd, text = got
        if self.d.own_day0(lab, nd):
            return None                                           # its type's own day-0 files gave it the config: never twice
        a = methods(nd.get("template"))[0]
        kind, phase = a.get("kind"), a.get("phase")
        if kind == "config_disk" and (a.get("media") or {}).get("filesystem") == "node_flash":
            # audit 12-13, D2-15: a config on the device's own flash (SR OS cf3:, named by its boot line) is not built
            # by twinax yet: said, never "applied", never waited on for a marker that cannot come
            return {"result": "failed", "way": "config disk", "reason": NO_FLASH}
        tenant = self.d.tenant(lab_id, node) if tenant is None else tenant
        step_s = self.d.timeout(lab)
        if kind == "console" or (kind == "config_disk" and phase in ("after_boot", "first_boot_console")):
            return self._type_in(lab_id, node, a, a.get("steps") or [], text, tenant, step_s, wake=phase != "first_boot_console", fresh=True)
        if kind == "config_disk" and (a.get("done_marker") or a.get("error_marker")):
            return self._taken(lab_id, node, a, text, tenant, step_s)
        return None

    def _now(self, lab_id, node):
        """The node as the lab holds it now -> (lab, its view, its saved config text), or None when it boots from
        scratch, has no saved config, or is gone."""
        import unl
        rel = self.d.rel_of(lab_id)
        if not rel:
            return None
        lab = self.d.lab(rel)
        nd = unl.view(lab.tree)["nodes"].get(int(node))
        if not nd or not boots_saved(lab.tree, node):
            return None
        text = saved(lab.tree, node)
        if isinstance(text, bytes):                              # an old lab's config in Latin-1: its letters, never "nothing to
            text = text.decode("latin-1")                        # give" without a word (Duet B-303)
        return (lab, nd, text) if isinstance(text, str) and text.strip() else None

    def _when_up(self, lab_id, node, tenant, patterns, seconds, then=None):
        """Short looks at a booting device's console until one of `patterns` shows -> then(console, index), in that same
        look (what it read is still on the screen), or the index. The console is never held between looks, and Enter is
        pressed only after two looks that showed nothing: a boot loader still printing is never interrupted, and a question
        or a half-typed line already on the screen is never entered (re-audit 12-14: an ASA 8 took its default, yes).
        Silent when `seconds` pass."""
        end, quiet, shown, heard, answered, asks = self.clock() + seconds, 0, "", "", {}, ""
        while True:
            self._still()                                         # the device booted again: that boot's own thread serves it
            try:
                with self.d.console(lab_id, node, tenant) as con:
                    text = con.listen(1.5)
                    heard = (con.screen or heard) + text           # a look is given new text only: what was asked before it
                    asks = unanswered(heard)                       # shows in the recorder's replay, or an earlier look read it
                    if not text.strip():
                        quiet += 1
                        if quiet >= 2 and not asks:
                            con.type("")
                            text = heard = con.listen(2.0)
                            asks = unanswered(heard)
                    else:
                        quiet = 0
                    if asks and not text.strip():                  # asked before this look: what the steps wait for may be that
                        text = con.buf = asks                      # very question (pfSense's "Should VLANs be set up now")
                    tail = "\n".join(text.split("\n")[-6:])
                    shown = ([r for r in text.split("\n") if r.strip()] or [shown])[-1]
                    for i, p in enumerate(patterns):
                        if p.search(tail if str(p.pattern).endswith("$") else text):
                            return then(con, i) if then else i
                    # a factory-fresh device's first-boot question: given its plain answer, as the old platform's scripts
                    # did, so its saved config can be typed (audit 12-13, D2-02: Enter is no answer to IOS's setup dialog)
                    for i, (q, word) in enumerate(FIRST_BOOT):
                        if q.search(asks) and answered.get(i, 0) < 3:
                            answered[i] = answered.get(i, 0) + 1
                            con.type(word)
                            heard = asks = ""
                            quiet = 0
                            break
            except Unreachable:
                pass
            if self.clock() >= end and asks:                      # no longer wait would help: said as what it is (Q8)
                raise NotUp(f"{NO_ANSWER}: its console was seen waiting for an answer, or at a line not entered "
                            f"({asks.strip()[-80:]!r}), and nothing was typed into that: finish it on its console, then give the config again")
            if self.clock() >= end:
                raise NotUp(f"{NO_ANSWER}: its console did not come up within {_span(seconds)}, the lab's script timeout "
                            f"(a device that boots slower needs a longer one: Lab details)"
                            + (f"; it showed last: {shown.strip()[-80:]!r}" if shown.strip() else ""))
            self.sleep(LOOK_S)

    def _talk(self, lab_id, node, method, steps, text, tenant, step_s, wake=True, wait_s=None, fresh=False):
        """The method's console steps once the console is up -> run_steps' result, or None (no step waits for anything;
        `fresh`: the lab, read again just before typing, gives the node no config any more). Raises ConfigError (Silent:
        the console never showed what the first step, or a login, waits for)."""
        steps = [s for s in steps if isinstance(s, dict)]
        first = next((s for s in steps if "expect" in s), None)
        if first is None:
            return None
        wait_s = step_s if wait_s is None else wait_s             # the lab's script timeout: how long its boot is waited for
        creds = self.d.settings(lab_id, node)
        targets = [_rx(first["expect"])] + ([_rx(first["skip_if"])] if "skip_if" in first else [])
        up = targets + [LOGIN, PASSWORD]                         # what reach() can go on from: the console is up
        if method.get("privilege") == "enable":
            up.append(USER_EXEC)
        if method.get("start_from") == "shell_or_cli":
            up.append(SHELL)

        restarted = []
        was_set = []                                              # kept here, not on one console: a link that drops after
                                                                  # the dialog is looked at again with a new one (review 4)
        def talk(con, _):
            try:
                return said(con)
            finally:
                if getattr(con, "set_secret", False):
                    was_set.append(True)

        def said(con):
            depth = reach(con, targets, creds if method.get("access") == "node_settings" else {}, method, step_s, wake=wake,
                          may_set=bool(text))
            try:
                self._still()
                now = self._now(lab_id, node) if fresh else (None, None, text)   # read again just before typing: an edit,
            except BaseException:                                 # or "boot from scratch", made while it booted is what counts
                leave(con, depth, method)
                raise
            if now is None:
                leave(con, depth, method)
                if getattr(con, "set_secret", False):
                    log.warning("device %s/%s: nothing was given (it boots from scratch now), but %s", str(lab_id)[:8], node, SET_NOTE)
                return None
            try:
                got = run_steps(con, steps, {"node_enable_secret": creds.get("enable")}, now[2], step_s)
            except Restart as r:
                if restarted:                                     # once: a device that asks again would restart forever
                    raise ConfigError("it was restarted for its config, and after the restart it asked for one again: "
                                      "nothing was typed; look at its console") from None
                restarted.append(True)
                con.type(r.send)
                try:                                              # its boot, on this same console, up to its sign-in (anywhere
                    con.find([_rx(r.wait) if r.wait else LOGIN], wait_s)              # in it: log lines may follow the prompt)
                except Unreachable:                               # the console closed with the restart: the next look waits
                    pass
                except Silent:
                    raise NotUp(f"{NO_ANSWER}: it was restarted for its config and did not come back within {_span(wait_s)}") from None
                raise
            lic = method.get("licence") if isinstance(method.get("licence"), dict) else None
            if lic and creds.get("licence") and lic.get("command"):
                con.type(str(lic["command"]))
                con.listen(1.0)
                for line in str(creds["licence"]).splitlines():
                    con.type(line)
                    con.listen(0.05)
                con.type("\x04")
                con.listen(2.0)
            leave(con, depth, method)
            if getattr(con, "set_secret", False):
                got = {**got, "set_secret": True}
            return got
        if method.get("wait_for"):                               # a line a factory-fresh device prints before it can be talked to:
            rx, end = _rx(method["wait_for"]), self.clock() + wait_s                 # read in its console record, never typed for
            while self.clock() < end:
                self._still()
                rec = self.d.record(lab_id, node)
                if rec is None or rx.search(rec):
                    break
                self.sleep(LOOK_S)
        try:
            try:
                got = self._when_up(lab_id, node, tenant, up, wait_s, talk)
            except Restart:                                       # back from its restart: the steps once more, from its sign-in
                got = self._when_up(lab_id, node, tenant, up, wait_s, talk)
        except ConfigError as e:                                  # a secret set on the way is said with the failure too:
            if was_set and SET_NOTE not in str(e):                # never a silent change (review 3)
                raise type(e)(f"{e}; before that, {SET_NOTE}") from e
            raise
        if was_set and isinstance(got, dict):
            got = {**got, "set_secret": True}
        return got

    def push(self, lab_id, node, tenant, method, text):
        """`text` typed into the running device now, in its configuration mode -> _type_in's answer."""
        # a new device's need alone. Its restart too: here it would lose, unsaid, what was typed since (vEOS, Duet V-27)
        steps = [{k: v for k, v in s.items() if k not in ("ports_up", "restart_if", "restart_send", "restart_wait")}
                 for s in method.get("steps") or []]
        return self._type_in(lab_id, node, method, steps, text, tenant, PUSH_S)

    def _type_in(self, lab_id, node, method, steps, text, tenant, step_s, wake=True, fresh=False):
        if "\0" in text:
            return {"result": "failed", "way": "console", "reason": "its saved config is not text: it was not typed into its console"}
        try:
            got = self._talk(lab_id, node, method, steps, text, tenant, step_s, wake, fresh=fresh)
        except ConfigError as e:
            return {"result": "failed", "way": "console", "reason": f"its saved config was not given: {_sentence(e)}"}
        if got is None:
            return None
        said = f"its saved config was typed into its console ({got['lines']} lines)" if got["lines"] else "its saved config was loaded from its config disk"
        n = int(got.get("refused_n") or len(got["refused"]))
        if n and not got["refused"]:                              # counted by the device itself, no line of ours named (Junos's
            said += f"; the device reported {n} error{'s' if n > 1 else ''} in it: look at its console"      # load; D2-05)
        elif n:
            said += (f"; the device refused {n} of them (line{'s' if n > 1 else ''} "
                     f"{', '.join(str(x) for x in got['refused'])}{' ...' if n > len(got['refused']) else ''})")
        if got.get("set_secret"):                                 # never a silent change (review 2 of 12-07, item 5)
            said += f"; {SET_NOTE}"
        # "partial": given, and not all of it taken: never "applied" for a config the device holds only in part (M70)
        return {"result": "partial" if n else "applied", "way": "console", "reason": said}

    def _taken(self, lab_id, node, method, text, tenant, step_s):
        """A config disk read by the device itself: its own word that it took it (`done_marker`), or refused it
        (`error_marker`), looked for in the console record; a family with a console fallback gets it typed in when the
        device asks its first-boot question instead (`when_missing: done_marker`)."""
        done = _rx(method["done_marker"]) if method.get("done_marker") else None
        bad = _rx(method["error_marker"]) if method.get("error_marker") else None
        fb = method.get("fallback") if isinstance(method.get("fallback"), dict) else None
        if fb is not None and not any(isinstance(s, dict) and "expect" in s for s in fb.get("steps") or []):
            fb = None
        end, seen = self.clock() + step_s, False                  # looked for as long as the lab's script timeout
        while self.clock() < end:
            self._still()
            rec = self.d.record(lab_id, node)
            if rec is None and fb is None:
                return None                                       # not recorded: the machine's "given" stands
            seen = seen or rec is not None
            rec = rec or ""
            m = bad.search(rec) if bad else None
            if m:
                line = rec[rec.rfind("\n", 0, m.start()) + 1:].split("\n")[0].strip()
                return {"result": "failed", "way": "disk", "reason": f"the device refused its saved config: {line[:200]}"}
            if done and done.search(rec):
                return {"result": "applied", "way": "disk", "reason": "the device said it took its saved config"}
            if fb is not None:                                    # it asks its first-boot question: the disk was not read
                try:
                    got = self._talk(lab_id, node, fb, fb.get("steps") or [], text, tenant, step_s, wake=False, wait_s=LOOK_S, fresh=True)
                    if got is None:
                        return None                               # boots from scratch now: nothing copied in
                    return {"result": "applied", "way": "console", "reason": "the device did not read its config disk: its saved config "
                                                                             "was copied in from its console, and it restarts with it"
                                                                             + (f"; {SET_NOTE}" if got.get("set_secret") else "")}
                except NotUp:
                    pass                                          # no question on its console yet: looked for again
                except ConfigError as e:
                    return {"result": "failed", "way": "console", "reason": f"its saved config was not given: {_sentence(e)}"}
            self.sleep(LOOK_S)
        if done and seen:                                         # its console was read all along and never said it: the
            return {"result": "failed", "way": "disk",            # machine's "applied" was a guess (audit 12-13, D2-06)
                    "reason": f"the device never said it took its config disk (waited {int(step_s)} s): see its console"}
        return None


def prompt_method(template, signs_in=False):
    """The family's console way to its privileged prompt (its read method, IOL's running one), or None when its prompt
    needs no `enable` (A28). signs_in: the device has a console login of its own saved, so a family that asks for one is
    signed in too (its check was typed into the login prompt: final audit, agy F-37)."""
    m = methods(template)[1]
    if m.get("kind") == "iol_nvram" and isinstance(m.get("running"), dict):
        m = m["running"]
    if m.get("kind") != "console" or not (m.get("privilege") == "enable" or m.get("mode") == "privileged_exec"
                                          or signs_in and m.get("access") == "node_settings"):
        return None
    return m if any(isinstance(s, dict) and "expect" in s for s in m.get("steps") or []) else None


def command_at_prompt(service, lab_id, nid, tenant, method, cmd, wait):
    """A28 (12-21): a check typed `show crypto ikev2 sa` at `HQ>` and failed on "% Invalid input", a reason that is not the
    lab's. Here it is typed at the family's privileged prompt: `enable` first (with the enable secret of the device's
    settings when it asks; a secret nobody gave is said in words), the console left as it was found after. -> what the
    command printed, its own line first."""
    steps = [s for s in method["steps"] if isinstance(s, dict)]
    first = next(s for s in steps if "expect" in s)
    prompt = _rx(first["expect"])
    cap = next((i for i, s in enumerate(steps) if "capture" in s), 0)
    setup = steps[:max(0, cap - 1)]                                  # the read's own steps before its command: paging off,
    creds = service.settings(lab_id, nid) if method.get("access") == "node_settings" else {}   # the privilege it checks
    with service.console(lab_id, nid, tenant) as con:
        depth = reach(con, [prompt], creds, method, REACH_S)
        try:
            run_steps(con, setup, {"node_enable_secret": (creds or {}).get("enable")}, None, REACH_S)
            con.ask(cmd)
            try:
                _, m = con.find([prompt], wait, terminal=True)
                out = con.take(m)
            except Silent:
                out = con.buf                                        # the window ended first: what it printed in it
        finally:
            leave(con, depth, method)
    return cmd + "\n" + out


RUNNER = Runner()


# ---------------------------------------------------------------- the routes (twinax's own, under /api/twinax)
def _lab_of(c):
    import unl
    core = _part("core")
    rel = core.need_lab(c.user)
    lab = RUNNER.d.lab(rel)
    return rel, lab, unl.view(lab.tree)


def _ids(c, view):
    nodes = c.body.get("nodes") if isinstance(c.body, dict) else None
    if nodes is None:
        return None
    core = _part("core")
    if not isinstance(nodes, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n in view["nodes"] for n in nodes):
        raise core.Fail(400, "nodes must be a list of this lab's device numbers")
    return nodes


def r_list(c):
    """Every device's saved config at a glance: has one, boots from it, how it reaches the device, can it be read back."""
    rel, lab, view = _lab_of(c)
    up = RUNNER.d.running(lab, c.user["tenant"])
    rows = []
    for nid, n in sorted(view["nodes"].items()):
        text = saved(lab.tree, nid)
        rows.append({"node": nid, "name": n.get("name"), "template": n.get("template"), "saved": text is not None,
                     "bytes": len(text.encode("utf-8") if isinstance(text, str) else text or b""), "boot": "saved" if boots_saved(lab.tree, nid) else "scratch",
                     "running": nid in up, **ways(n.get("template"))})
    return rows


def _one(c, view):
    core = _part("core")
    try:
        nid = int((c.q or {}).get("node") or (c.body or {}).get("node"))
    except (TypeError, ValueError):
        raise core.Fail(400, "node is a device number")
    if nid not in view["nodes"]:
        raise core.Fail(404, "no such device in this lab")
    return nid


def r_get(c):
    rel, lab, view = _lab_of(c)
    nid = _one(c, view)
    text = saved(lab.tree, nid)
    return {"node": nid, "name": view["nodes"][nid].get("name"), "data": text.decode("utf-8", "replace") if isinstance(text, bytes) else text or "",
            "binary": isinstance(text, bytes), "boot": "saved" if boots_saved(lab.tree, nid) else "scratch", **ways(view["nodes"][nid].get("template"))}


def r_put(c):
    """The editor's save and an upload: the text becomes the device's saved config ("" deletes it). `boot` (optional):
    "saved" or "scratch"."""
    core = _part("core")
    rel, lab, view = _lab_of(c)
    nid = _one(c, view)
    data = c.body.get("data")
    if not isinstance(data, str):
        raise core.Fail(400, "data is the config's text")
    item = {"node": nid, "config": data}
    if c.body.get("boot") in ("saved", "scratch"):
        item["boot_from_saved"] = c.body["boot"] == "saved" and bool(data)
    _edit(lab, [item], c.user["username"])
    return r_get(c)


def r_download(c):
    rel, lab, view = _lab_of(c)
    nid = _one(c, view)
    core = _part("core")
    text = saved(lab.tree, nid)
    if text is None:
        raise core.Fail(404, "that device has no saved config")
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", view["nodes"][nid].get("name") or f"node{nid}") + ".cfg"
    c.handler.reply(200, raw=text if isinstance(text, bytes) else text.encode("utf-8"), ctype="text/plain; charset=utf-8",
                    extra={"Content-Disposition": f'attachment; filename="{name}"'})
    return core.SENT


def r_boot(c):
    """Boot from saved / from scratch, for the devices named or every device. A device with no saved config stays "from
    scratch" and is named in `skipped`."""
    core = _part("core")
    rel, lab, view = _lab_of(c)
    if c.body.get("from") not in ("saved", "scratch"):
        raise core.Fail(400, 'from is "saved" or "scratch"')
    on, ids = c.body["from"] == "saved", _ids(c, view)
    ids = sorted(view["nodes"]) if ids is None else ids
    take = [n for n in ids if not on or saved(lab.tree, n)]
    if take:
        _edit(lab, [{"node": n, "boot_from_saved": on} for n in take], c.user["username"])
    return {"from": c.body["from"], "nodes": take, "skipped": [n for n in ids if n not in take]}


def r_clear(c):
    """Delete saved configs, for the devices named or every device; each then boots from scratch."""
    rel, lab, view = _lab_of(c)
    ids = _ids(c, view)
    ids = sorted(view["nodes"]) if ids is None else ids
    had = [n for n in ids if saved(lab.tree, n) is not None or boots_saved(lab.tree, n)]
    if had:
        _edit(lab, [{"node": n, "config": None, "boot_from_saved": False} for n in had], c.user["username"])
    return {"deleted": had}


def r_export(c):
    rel, lab, view = _lab_of(c)
    return RUNNER.export(rel, _ids(c, view), c.user["tenant"], c.user["username"])


def _refuse_locked(lab):
    """Fail 409 with the lock's sentence when the lab is locked: its saved configs are part of it (D14, review D18)."""
    import l6f_labmeta
    tree = getattr(lab, "tree", None)
    if tree is None:
        return
    with getattr(lab, "lock", None) or contextlib.nullcontext():
        why = l6f_labmeta.refusal(tree, {"op": "set_config"})
    if why:
        raise _part("core").Fail(409, why)


def _edit(lab, items, by):
    """One `set_config` edit per device (each is its own event and undo step; the engine saves them together). A locked
    lab is never changed here: refused as the canvas refuses it (full review 12-06, D14)."""
    core = _part("core")
    _refuse_locked(lab)
    try:
        for it in items:
            lab.apply({"op": "set_config", **it}, by)
    except ValueError as e:
        raise core.Fail(getattr(e, "code", 400), str(e))


ROUTES = {("GET", "/configs/saved"): r_list, ("GET", "/configs/node"): r_get, ("POST", "/configs/node"): r_put,
          ("GET", "/configs/node/download"): r_download, ("POST", "/configs/boot"): r_boot, ("POST", "/configs/clear"): r_clear,
          ("POST", "/configs/export"): r_export}
# what role "user" may not ask: that role "cannot change topology, configs or files" (policy.py), and an export rewrites
# the lab's saved configs (a run-only account overwrote a training lab's prepared ones: audit 12-13, D2-08; the old
# /configs/save was refused to it as well)
CHANGES_LAB = {"/configs/node", "/configs/boot", "/configs/clear", "/configs/export"}


def register(core):
    """The service's start: this module's routes join twinax's own (a viewer may read, never change)."""
    core.EXTRA_ROUTES.update(ROUTES)
    changes = getattr(core, "CHANGES_LAB", None)          # the service's own set (a stand-in core of a test has none)
    if changes is not None:
        changes.update(CHANGES_LAB)

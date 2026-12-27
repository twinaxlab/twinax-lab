"""Carry a device's unsaved config across a move (warm / quick). twinax restores the device's own config; it never changes it to
reach the device: no allowaccess, no default passwords, no `write mem` for the user. Commands written from public vendor docs.

    kind_of(template)                 -> a key of TYPES, or None (not covered)
    Carrier(io, kind, cred_ok).read() -> {"running": str, "saved": str}      io(send=None, wait=) -> console text (core.console_io shape)
    needs_carry(running, saved, kind) -> bool                                 running differs from saved after normalising
    apply(io, kind, text)             -> None                                 types the running config into a fresh device
    same(a, b, kind)                  -> bool                                 equal after normalising
    plan(io, kind, have_cred)         -> ("none"|"carry"|"cannot", why)       what the move popup says BEFORE the user confirms

Not coverable by config (lost by nature): ARP/routing tables, DHCP leases, processes inside a Linux guest."""
import re

# kind -> how to read / apply. `more`: command that turns paging off. `conf`/`end`: enter / leave config mode.
# `saved`: None = no separate startup-config command.
TYPES = {
    "ios":   {"more": "terminal length 0", "running": "show running-config", "saved": "show startup-config", "conf": "configure terminal", "end": "end", "skip": r"^(Building configuration.*|Current configuration.*|Using \d+ out of.*|!\s*(Last|NVRAM|Time).*|ntp clock-period.*|end)$"},
    "nxos":  {"more": "terminal length 0", "running": "show running-config", "saved": "show startup-config", "conf": "configure terminal", "end": "end", "skip": r"^(!Command:.*|!Running configuration last done.*|!Time:.*|!Startup config saved at.*|version .*)$"},
    "eos":   {"more": "terminal length 0", "running": "show running-config", "saved": "show startup-config", "conf": "configure terminal", "end": "end", "skip": r"^(! Command:.*|! device:.*|! boot system.*)$"},
    "asa":   {"more": "terminal pager 0", "running": "show running-config", "saved": "show startup-config", "conf": "configure terminal", "end": "end", "skip": r"^(: Saved|: Written by.*|: Hardware:.*|ASA Version.*|Cryptochecksum:.*|: \S+ up \d.*)$"},
    "junos": {"more": "set cli screen-length 0", "running": "show configuration | display set", "saved": None, "conf": "configure", "end": "commit and-quit", "skip": r"^$"},
    "forti": {"more": None, "running": "show full-configuration", "saved": None, "conf": None, "end": None, "skip": r"^(#config-version=.*|#conf_file_ver=.*|#buildno=.*|#global_vdom=.*)$"},
    "vyos":  {"more": None, "running": "show configuration commands", "saved": None, "conf": "configure", "end": "commit\nexit", "skip": r"^$"},
    "mikrotik": {"more": None, "running": "/export", "saved": None, "conf": None, "end": None, "skip": r"^(#.*|\s*)$"},
    "vpcs":  {"more": None, "running": "show", "saved": None, "conf": None, "end": None, "skip": r"^$"},
}
# Junos shows the committed config on disk. VyOS commit and save are separate.
NO_CARRY = ("junos", "forti", "mikrotik", "vpcs")
# Template name -> kind. Prefix match on the template key; unknown = not covered (the popup says so).
TEMPLATES = (("vios", "ios"), ("viosl2", "ios"), ("iol", "ios"), ("csr", "ios"), ("c8000v", "ios"), ("cat9kv", "ios"), ("c1710", "ios"),
             ("c3725", "ios"), ("c7200", "ios"),
             ("nxos", "nxos"), ("veos", "eos"), ("asa", "asa"), ("vsrx", "junos"), ("vmx", "junos"), ("vqfx", "junos"), ("junos", "junos"),
             ("fortinet", "forti"), ("fortigate", "forti"), ("vyos", "vyos"), ("mikrotik", "mikrotik"), ("vpcs", "vpcs"))
PROMPT = re.compile(r"[#>$] ?$")
# FortiGate / MikroTik / VPCS / VyOS(op mode) have no "enter config mode" line: `forti` and `mikrotik` take the config as commands
# at the top level; `vpcs` has no config to apply beyond what `show` prints (ip), applied as the `ip` line.
FORTI_ONLY_APPLY = ("forti",)


def kind_of(template):
    t = str(template or "").lower().replace("-", "").replace("_", "")
    for pre, k in TEMPLATES:
        if t.startswith(pre):
            return k
    return None


_BANNER = re.compile(r"^banner (\S+) \^C(.*)$")


def banner_blocks(text):
    """{banner type: its text} and the lines outside banners, from a config as `show running-config` prints it (^C delimiters)."""
    lines, out, blocks, i = str(text or "").replace("\r", "").split("\n"), [], {}, 0
    while i < len(lines):
        m = _BANNER.match(lines[i].strip())
        if not m:
            out.append(lines[i]); i += 1
            continue
        body = [m.group(2)]
        while "^C" not in body[-1] and i + 1 < len(lines):
            i += 1
            body.append(lines[i])
        blocks[m.group(1)] = "\n".join(body).split("^C", 1)[0].strip()
        i += 1
    return blocks, "\n".join(out)


def to_type(running, saved, kind):
    """What to type on the target: the running config, minus banners the target already has from the saved config (a long
    banner never reads back the way it was typed: retyping an unchanged one only costs time). A changed banner is kept."""
    if kind not in ("ios", "nxos", "eos", "asa") or saved is None:
        return running
    have = banner_blocks(saved)[0]
    run_b, rest = banner_blocks(running)
    keep = [f"banner {k} ^C{v}^C" for k, v in run_b.items() if have.get(k) != v]
    return "\n".join([rest] + keep)


def _blocks(text, kind):
    """[(top line, [its indented lines])] of a normalised config (IOS-style sections); flat OSes: every line its own block."""
    out = []
    for l in normalise(text, kind).split("\n"):
        if not l.strip():
            continue
        if l[:1] in (" ", "\t") and out and kind not in ("junos", "vyos", "mikrotik"):
            out[-1][1].append(l)
        else:
            out.append((l, []))
    return out


def delta(want, have, kind):
    """What to type so a device that has config `have` ends up with `want` (banners aside, see to_type): every section or line
    of `want` that `have` lacks, a section as its header plus only its missing lines (never a child line without its parent).
    Typing only this, not the whole config, is what makes a carry fast."""
    got = {}
    for top, kids in _blocks(have, kind):
        got.setdefault(top, set()).update(kids)
    out = []
    for top, kids in _blocks(want, kind):
        if top not in got:
            out += [top] + kids
        else:
            miss = [k for k in kids if k not in got[top]]
            if miss:
                out += [top] + miss
    return "\n".join(out)


KEPT = re.compile(r"crypto pki |boot-(start|end)-marker|version |banner |[!:#]|end$|set interfaces ethernet \S+ hw-id ")     # never undone


def _lists(text, kind):
    """{access list: its lines in order}. The order decides what such a list does. A list whose lines carry their numbers needs no care."""
    out = {}
    for top, kids in _blocks(text, kind):
        m = re.match(r"access-list \S+(?= )", top)
        if m and kind in ("ios", "asa"):
            out.setdefault(m[0], []).append(top)
        elif re.match(r"(ip|ipv6) access-list ", top) and not all(re.match(r"\s*(sequence )?\d+ ", k) for k in kids):
            out[top] = kids
    return out


def change(want, have, kind, only=None):
    """What to type so a device that has config `have` ends up with `want`: undo() and delta(), and an access list whose lines are not
    in their order is typed again whole. IOS takes the whole numbered list away on a `no` of one of its lines, and a line added
    goes to the end (second reader 12-26)."""
    if kind in PRIV:
        old, new, own = _lists(have, kind), _lists(want, kind), None if only is None else _lists(only, kind)
        first, done = [], set()
        for key, lines in new.items():
            others = [l for l in old.get(key, []) if l not in lines and own is not None and l not in own.get(key, [])]     # not ours to undo
            now = [l for l in old.get(key, []) if l not in others]
            if now == lines[:len(now)]:
                continue                                              # the same, or only lines to add at its end
            done.add(key)
            named = not key.startswith("access-list")
            first += (["no " + l for l in old[key]] if kind == "asa" and not named else ["no " + key]) + ([key] if named else []) + lines + others
        rest = lambda text: "\n".join("\n".join([top] + kids) for top, kids in _blocks(text, kind)
                                      if top not in done and " ".join(top.split()[:2]) not in done)
        if done:
            want, have = rest(want), rest(have)
    else:
        first = []
    return "\n".join(x for x in ("\n".join(first), undo(want, have, kind, only), delta(want, have, kind)) if x)


def undo(want, have, kind, only=None):
    """What to type so a device that has config `have` loses what `want` no longer holds (final audit B-010: a route removed and
    not saved came back with the move; so did the `shutdown` of a port that had been switched on). `only`: a config; just the
    lines that stand in it too are looked at (what the device booted from: lines a device writes by itself are left alone). An empty
    one: the device was never saved and booted as new, where a port's `shutdown` is what a running config never says is gone."""
    if kind not in PRIV and kind != "vyos":
        return ""
    keep, own, out = {}, None if only is None else {}, []
    for into, text in ((keep, want), (own, only)):
        if into is not None:
            for top, kids in _blocks(text, kind):
                into.setdefault(top, []).extend(kids)
    neg = lambda l: l.strip()[3:] if l.strip().startswith("no ") else "no " + l.strip()
    # `no X` beside a wanted `X ...`: typing the wanted line is what ends it
    covered = lambda l, among: l.strip().startswith("no ") and any(w.strip().startswith(l.strip()[3:]) for w in among)
    for top, kids in _blocks(have, kind):
        if only == "" and kind != "vyos":
            if top.startswith("interface ") and top in keep and " shutdown" in kids and " shutdown" not in keep[top]:
                out += [top, " no shutdown"]
            continue
        if KEPT.match(top) or own is not None and top not in own:
            continue
        if top not in keep:
            if kind == "vyos":
                out.append("delete" + top[3:])
            elif not covered(top, keep):
                out.append(neg(top))
            continue
        gone = [k for k in kids if k not in keep[top] and (own is None or k in own[top]) and not covered(k, keep[top])]
        if gone:
            out += [top] + [" " + neg(k) for k in gone]
    return "\n".join(out)


def changed_banners(running, saved, kind):
    """The banners of `running` that differ from `saved`, as `banner <type> ^C<text>^C` (typable() retypes them safely): the
    target boots with the saved ones, so only an unsaved banner change needs typing."""
    if kind not in ("ios", "nxos", "eos", "asa"):
        return ""
    have = banner_blocks(saved or "")[0]
    return "\n".join(f"banner {k} ^C{v}^C" for k, v in banner_blocks(running)[0].items() if have.get(k) != v)


def normalise(text, kind, banners=False):
    """Drop what changes by itself (timestamps, banners, byte counters) and the echo of the command; keep the order of lines
    for ordered OSes, sort them for OSes that reorder on print (Junos set lines, VyOS)."""
    t = TYPES.get(kind)
    if not t:
        return str(text or "").strip()
    skip = re.compile(t["skip"])
    if kind in ("ios", "nxos", "eos", "asa") and not banners:
        text = banner_blocks(text)[1]                                 # banners never read back as typed: compared apart, never line by line
    out = []
    for raw in str(text or "").replace("\r", "").split("\n"):
        l = raw.rstrip()
        if not l.strip() or skip.match(l.strip()) or PROMPT.search(l) and len(l) < 60 and " " not in l.strip().rstrip("#>$"):
            continue
        if l.strip() in (t["running"], t["saved"] or "\0", t["more"] or "\0"):
            continue                                                  # the typed command echoed back
        l = re.sub(r"\b\d+ (bytes|packets) (input|output)\b.*", "", l)
        if l.lstrip()[:1] in ("!", "#", ":"):                         # a comment's clock moves; a setting's is the setting: an IPv6
            l = re.sub(r"\d{1,2}:\d{2}:\d{2}(\.\d+)?", "", l)          # address or a timeout was typed with a piece missing (final audit B-26)
        out.append(l.strip() if kind in ("junos", "vyos") else l)
    if kind in ("junos", "vyos", "mikrotik"):
        out = sorted(set(out))
    return "\n".join(out).strip()


def same(a, b, kind):
    return normalise(a, kind) == normalise(b, kind)


def needs_carry(running, saved, kind):
    """Does the captured running config contain settings to restore after a restart?"""
    if kind in NO_CARRY:
        return False
    if TYPES[kind]["saved"] is None:
        return bool(normalise(running, kind)) and saved is not None and not same(running, saved, kind)
    return not same(running, saved, kind)


def plan(io, kind, have_cred):
    """Before the user confirms. Returns (state, why): "none" = nothing to carry or not needed, "carry", "cannot" (with the plain
    sentence for that tile). Never changes the device; a read-only look at the console only."""
    if kind is None:
        return "cannot", "Changes not saved on this device will be lost."
    if kind in NO_CARRY:
        return "none", ""
    try:
        login(io, have_cred if isinstance(have_cred, dict) else None)
        r = Carrier(io, kind).read()
    except (ReadFail, NoCred):
        return "cannot", "Changes not saved on this device will be lost."
    return ("carry", "") if needs_carry(r["running"], r["saved"], kind) else ("none", "")


READY = re.compile(r"(login:|username:|password:|[>#$%\]] ?)\s*$", re.I)


def ready(io):
    """Does the console show a settled device prompt (a login prompt counts: the OS is up)? Read-only: it only presses Enter.
    A prompt that is still changing (hostname not loaded yet, boot messages) is not ready: two looks a few seconds apart must show
    the same last line and nothing else, or the config typed next would land in the wrong mode."""
    try:
        a = [l.strip() for l in (io(send=None, wait=1.5) or "").replace("\r", "").split("\n") if l.strip()]
        if not a or not READY.search(a[-1]):
            return False
        b = [l.strip() for l in (io(send=None, wait=3.0) or "").replace("\r", "").split("\n") if l.strip()]
    except Exception:
        return False
    if not b or READY.search(b[-1]) is None or a[-1] != b[-1]:
        return False
    first = b.index(b[-1])                                            # text before the prompt (an exec banner shown on connect) is fine;
    return all(l == b[-1] for l in b[first:])                         # anything after it means the device is still printing


class ReadFail(Exception):
    pass


class NoCred(Exception):
    """The console asks for a login and twinax has none stored for that node. Never guessed, never defaulted."""


PRIV = ("ios", "nxos", "eos", "asa")                                  # `show running-config` / `configure terminal` need privileged mode (#)


def login(io, cred, kind=None):
    """From whatever the console shows to a command prompt, with the user's stored credentials for this node only.
    Open consoles need none. Raises NoCred when asked and nothing is stored, ReadFail when it does not get to a prompt.
    For PRIV kinds a user-mode prompt (`S1>`, where a freshly booted device sits) is raised with `enable`."""
    tail = lambda s: ([l for l in (s or "").split("\n") if l.strip()][-1:] or [""])[0]
    out = io(send=None, wait=1.5)
    for _ in range(4):
        last = tail(out).lower()
        if "login:" in last or "username:" in last:
            if not (cred and cred.get("user")):
                raise NoCred()
            out = io(send=cred["user"], wait=2.5, wake=False)
        elif "password:" in last:
            if not (cred and cred.get("password")):
                raise NoCred()
            out = io(send=cred["password"], wait=3.5, wake=False)
            if "login incorrect" in out.lower() or "login:" in tail(out).lower():
                raise NoCred()                                        # wrong stored password: stop, never keep guessing
        else:
            break
    if not PROMPT.search(tail(out)):
        raise ReadFail("no prompt")
    if kind in PRIV and tail(out).rstrip().endswith(">"):
        out = io(send="enable", wait=2.0, wake=False)
        if "password:" in tail(out).lower():
            if not (cred and cred.get("password")):
                raise NoCred()                                        # an enable secret twinax was never given: never guessed
            out = io(send=cred["password"], wait=2.5, wake=False)
        if not tail(out).rstrip().endswith("#"):
            raise ReadFail("not privileged")
    return True


BANNER = re.compile(r"^banner (\S+) \^C(.*)$")


def typable(lines):
    """IOS prints a banner's delimiter as the two characters ^C. Typed back like that, `^` becomes the delimiter and every later
    line is swallowed as banner text (the console then shows no prompt for minutes). Retype each banner with a delimiter that
    does not occur in its text."""
    out, i = [], 0
    while i < len(lines):
        m = BANNER.match(lines[i].strip())
        if not m:
            out.append(lines[i]); i += 1
            continue
        kind, rest, body = m.group(1), m.group(2), []
        if "^C" in rest:                                                # one line: banner motd ^Ctext^C
            body.append(rest.split("^C", 1)[0])
        else:
            body.append(rest)
            i += 1
            while i < len(lines) and "^C" not in lines[i]:
                body.append(lines[i]); i += 1
            if i < len(lines):
                body.append(lines[i].split("^C", 1)[0])
        text = "\n".join(body)
        # a banner holding every usual delimiter: any printable character it lacks (Antigravity 12: StopIteration)
        d = next((c for c in "#%~|@!&*" + "".join(map(chr, range(33, 127))) if c not in text), "\x03")
        out += [f"banner {kind} {d}{body[0]}"] + body[1:] + [d] if len(body) > 1 else [f"banner {kind} {d}{body[0]}{d}"]
        i += 1
    return out


class Carrier:
    def __init__(self, io, kind):
        self.io, self.kind, self.t = io, kind, TYPES[kind]

    def _cmd(self, cmd, wait=2.0, until=PROMPT, limit=60):
        """Send a command and keep reading until a prompt ends the output."""
        out = self.io(send=cmd, wait=wait) or ""
        empty = 0
        for _ in range(limit):
            tail = ([l for l in out.split("\n") if l.strip()][-1:] or [""])[0]
            if PROMPT.search(tail) and not re.search(r"--\s*more\s*--", tail, re.I):
                return out
            nxt = self.io(send=None, wait=wait) or ""
            empty = 0 if nxt else empty + 1
            if empty >= 3:                                            # the serial console takes one client: the previous one may
                break                                                 # still be closing, so one empty read is not "no prompt"
            out += nxt
        raise ReadFail(f"no prompt after {cmd}: ...{out[-80:]!r}")         # what the console last showed: the log says why

    @staticmethod
    def after_echo(out, cmd):
        """Only what the command printed: a new console session first shows whatever the device prints on connect (an IOS
        exec banner, log lines), which is not part of the config. Cut at the last echo of the command."""
        lines = out.replace("\r", "").split("\n")
        at = max((i for i, l in enumerate(lines) if l.rstrip().endswith(cmd)), default=-1)
        return "\n".join(lines[at + 1:]) if at >= 0 else out

    def read(self):
        if self.t["more"]:
            self._cmd(self.t["more"], 1.0)
        run = self.after_echo(self._cmd(self.t["running"], 3.0), self.t["running"])
        if len(normalise(run, self.kind)) < 3 and self.kind != "vpcs":
            raise ReadFail("empty config")
        if self.t["saved"]:
            saved = self.after_echo(self._cmd(self.t["saved"], 3.0), self.t["saved"])
            if len(normalise(saved, self.kind).split("\n")) < 3:      # "startup-config is not present": a sentence, never a config
                saved = ""
        else:
            saved = run if self.kind in NO_CARRY else ""              # VyOS may have committed changes still only in RAM
        return {"running": run, "saved": saved}

    def apply(self, text):
        t = self.t
        lines = [l.rstrip() for l in normalise(text, self.kind, banners=True).split("\n") if l.strip()]
        if self.kind in ("junos", "vyos"):
            lines = [l for l in lines if l.startswith(("set ", "delete "))]
        if self.kind in PRIV:
            lines = typable(lines)
        if not lines:
            return
        if t["conf"]:
            out = self.io(send=t["conf"], wait=1.5) or ""
            conf = re.compile(r"\(config[^)]*\)\s*[#>]|\[edit[^\]]*\]|^\s*\S*\(config")
            tail = lambda s: ([l for l in s.replace("\r", "").split("\n") if l.strip()][-1:] or [""])[0]
            for _ in range(8):                                        # the banner comes first, the config prompt a moment later
                if conf.search(tail(out)):
                    break
                out += self.io(send=None, wait=1.0) or ""
            if not conf.search(tail(out)):
                raise ReadFail("not in config mode")                  # never type a config into a prompt that is not one
        for l in lines:
            if re.search(r"\[(confirm|yes/no)\]\s*:?\s*$|\[y/n\]\s*:?\s*$", self.io(send=l, wait=0.3) or "", re.I) and l.strip().startswith("no "):
                self.io(send="y", wait=0.3)                           # `no username ...` asks before it does it
        if self.kind in PRIV:
            self.io(send="\x1a", wait=0.5)                               # Ctrl-Z: closes any half-open mode, never leaves the console stuck
        for e in (t["end"] or "").split("\n"):
            if e:
                self.io(send=e, wait=2.0)


def apply(io, kind, text):
    Carrier(io, kind).apply(text)

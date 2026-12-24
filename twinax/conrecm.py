"""The master's side of the console record (engine spec, section 5): reading a record wherever the device runs, and
keeping this machine's recorder tidy.

The recorder itself is agent/conrecd.py in its own unit (twinax-console); this module only talks to its control socket.
No recorder on this machine = every call here answers None/False.
"""
import base64, logging, os, re, sys, threading, time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import conrecd

REPLAY = conrecd.REPLAY
MISSING = "no console record on this machine (the recorder is not running there)"


def lab_records(lab_id):
    """The lab's recording switch (audit CB-26, decision D14): on unless turned off for the lab (its data file)."""
    import json
    try:
        import core
        with open(os.path.join(core.DATA, "labs", f"{lab_id}.json")) as f:
            return json.load(f).get("record_consoles", True) is not False
    except (OSError, ValueError, ImportError):
        return True


def front(console_port, call=conrecd.call):
    """The port on which a console of this machine is reached now: the device's own, or the recorder's when the recorder
    holds that console as its only client. No recorder = the device's own, as before."""
    r = call({"op": "front", "port": int(console_port)})
    return int(r["serve"]) if r and r.get("ok") and r.get("serve") else int(console_port)


def held_by_agent(lab_id, node, call=conrecd.call):
    """True when this machine's agent holds the device's console (its attachment carries a tag: the agent's own). Such a
    console is the agent's device and start: the master never lets go of it (fixes15), only its agent does."""
    r = call({"op": "list"}) or {}
    return any(d.get("lab") == lab_id and int(d.get("node") or 0) == int(node) and d.get("tag") is not None
               for d in r.get("devices") or [])


def detach(lab_id, node, end=True, call=conrecd.call, mine=False):
    """The recorder lets go of a console the master attached. `mine`: the caller has just seen that it is
    one of the master's (the tidy's own list)."""
    if not mine and held_by_agent(lab_id, node, call):
        logging.getLogger("engine").warning("console of %s/%s: held by this machine's agent, not let go by the master", str(lab_id)[:8], node)
        return False
    r = call({"op": "detach", "lab": lab_id, "node": int(node), "end": end})
    return bool(r and r.get("ok"))


def remove(lab_id, node, call=conrecd.call):
    if held_by_agent(lab_id, node, call):
        logging.getLogger("engine").warning("console record of %s/%s: held by this machine's agent, not removed by the master", str(lab_id)[:8], node)
        return False
    r = call({"op": "remove", "lab": lab_id, "node": int(node)})
    return bool(r and r.get("ok"))


STALE_S = 120                 # an attachment of ours with no device behind it for this long is let go (a start takes seconds)
_gone, _tidied = set(), [0.0]


def tidy(running, labs, call=conrecd.call):
    """Nothing is left behind on this machine. `running` = {(lab id, node)} whose untagged attachment is still meant,
    `labs` = the lab ids that exist. An attachment the master made (untagged) whose device is not there is ended (it would dial that port forever, and take the console
    of the next device that gets it); the records of a lab that no longer exists go, once it was missing on two passes.
    -> (attachments ended, labs removed)."""
    r = call({"op": "list"})
    if not r or not r.get("ok"):
        return 0, 0
    ended, held = 0, set()
    for d in r.get("devices") or []:
        key = (d.get("lab"), int(d.get("node") or 0))
        if d.get("tag") is None and not d.get("connected") and key not in running and (d.get("age") or 0) > STALE_S:
            ended += bool(detach(key[0], key[1], call=call, mine=True))
        else:
            held.add(key[0])
    removed, missing = 0, set()
    if labs:                                               # an unreadable lab folder says nothing about which labs exist
        missing = {l for l in (call({"op": "labs"}) or {}).get("labs") or [] if l not in labs and l not in held}
        for l in sorted(missing & _gone):
            removed += bool((call({"op": "remove_lab", "lab": l}) or {}).get("ok"))
    _gone.clear(); _gone.update(missing)
    return ended, removed


def _kept():
    """The labs the cluster still keeps: listed (a file away is listed for 10 min), then noted as gone for 7 days, its disks
    with it (audit 67). The record of a stopped device lives as long as its disk; a delete takes the lab off all three."""
    ctl = getattr(sys.modules.get("cluster"), "CTL", None)
    try:
        with ctl._labs_lock:
            labs = ctl._labs
            return set(labs.get("list") or ()) | set(labs.get("seen") or ()) | set(labs.get("gone") or ())
    except AttributeError:                                # no cluster: only the lab files say
        return set()


def tick(every=60.0):
    """From the service's 5 s loop; does its work once a minute."""
    if time.time() - _tidied[0] < every:
        return
    _tidied[0] = time.time()
    core = sys.modules.get("core")
    if core is None:
        return
    here = set(core.lab_paths())
    ended, removed = tidy(set(), here | _kept() if here else here)   # every device runs under an agent, whose attachments are its own
    if ended or removed:
        logging.getLogger("engine").info("console record tidied: %s attachment(s) without a device ended, %s deleted lab(s) removed", ended, removed)


def read_local(lab_id, node, boot=None, offset=0, limit=1 << 20, call=conrecd.call):
    """One boot of a device's record from this machine's recorder. -> {boot, boots, offset, next, data (bytes), first_line,
    info} or {"missing": sentence}."""
    r = call({"op": "read", "lab": lab_id, "node": int(node), "boot": boot, "offset": int(offset or 0), "limit": int(limit or (1 << 20))})
    if not r or not r.get("ok"):
        return {"missing": MISSING}
    try:
        data = base64.b64decode(r.get("data") or "")
    except ValueError:
        data = b""
    return {"boot": r.get("boot"), "boots": r.get("boots") or [], "offset": r.get("offset") or 0, "next": r.get("next") or 0, "data": data,
            "first_line": r.get("first_line") or "", "info": r.get("info") or []}


def _member(lab_id, node):
    """(The cluster, the other machine this device runs on); None for one of this machine, its own agent's included: the
    two have one recorder."""
    cl = sys.modules.get("cluster")
    ctl = getattr(cl, "CTL", None) if cl else None
    mid = ctl.placement.member_of(lab_id, node) if ctl else None
    return ctl, None if not mid or mid in ("master", getattr(ctl, "_own_agent_id", lambda: None)()) else mid


def _runs(ctl, mid, lab_id, node):
    """The device as that machine's last report has it, or {}."""
    return next((e for e in (ctl.reports.get(mid) or {}).get("running", []) if e["lab"] == lab_id and e["node"] == int(node)), {})


def _seat(lab_id, node, target=None):
    """_member, for the console at `target` (host, port): in a move two machines run the device, each with a record of its
    own, and the placement names the one it leaves (readers 12-15, V2): the address says whose console it is."""
    ctl, mid = _member(lab_id, node)
    if not ctl or not target:
        return ctl, mid
    named = [m.id for m in ctl.store.all() if target[0] in (m.addr, m.dial)]
    if not named:                                          # a name that was looked up is not in the list: the placement's
        return ctl, None if str(target[0]).startswith("127.") else mid
    if mid not in named:
        mid = next((i for i in named if _runs(ctl, i, lab_id, node)), named[0])
    return ctl, None if mid == getattr(ctl, "_own_agent_id", lambda: None)() else mid


def here(lab_id, node, target=None):
    """Is the device's record this machine's own, read at once? Another machine's is asked through its next heartbeat."""
    return _seat(lab_id, node, target)[1] is None


def length(lab_id, node, target=None):
    """How many bytes the device had printed in this boot at its machine's last report; None = not said."""
    ctl, mid = _seat(lab_id, node, target)
    n = _runs(ctl, mid, lab_id, node).get("rec_bytes") if ctl and mid else None
    return n if isinstance(n, int) else None


def read(lab_id, node, boot=None, offset=0, limit=1 << 20, target=None):
    """A device's record wherever it runs: this machine's recorder for a device on the master, the member's for a placed
    one (asked through that member's agent)."""
    ctl, mid = _seat(lab_id, node, target)
    if mid is None:
        return read_local(lab_id, node, boot, offset, limit)
    try:
        return ctl.console_read(mid, lab_id, int(node), boot, offset, limit)
    except Exception as e:
        logging.getLogger("engine").warning("console record of %s/%s on %s not read: %s", lab_id, node, mid, e)
        return {"missing": "the machine this device runs on did not answer"}


# What a console shows when nobody is there: a device that logs its console out after some idle minutes prints it again each
# time (owner 12-20: his switch's "con0 is now available" put the console mark back on it all evening, with nothing to read).
_ESC = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[ -/]*[0-~]|[\x00-\x08\x0b-\x1f\x7f]")
_IDLE = re.compile(rb"(?:\S+ )?(?:con|tty|vty)\S* is now available|press (?:return|enter) to get started[.!]?|(?:[\w.@-]+ )?(?:login|username|password):"
                   rb"|(?:\[[^\]]{1,80}\]|<[\w.-]{1,64}|[\w.@:~/()-]{0,80})\s?[>#$%]", re.I)
NEWS_TAIL = 8192
NEWS_RETRY_S = 30.0
_GAP = len(conrecd.conrec.GAP)
_news, _news_lock, _news_off = {}, threading.Lock(), [0.0]      # (lab, node) -> _Judged; when this machine's recorder is asked again


class _Judged:
    """How far one device's record was judged: `size` (-1 = never), `shown` = the end it was given; `end` = where the last
    whole line that says something ended, `to` = where the next look begins (the line not finished yet), `cut` = how many
    bytes the file is shorter than what was printed."""
    def __init__(self):
        self.size, self.shown, self.end, self.to, self.cut, self.busy, self.again = -1, 0, 0, 0, 0, False, 0.0
        self.prompt = False     # the record ends at a prompt (a login, a shell): the device is up (owner 12-24: Booting at login)


def says(line):
    """Is this console line something to read, not a part of the screen of a console nobody uses?"""
    text = _ESC.sub(b"", line).strip()
    return bool(text) and not _IDLE.fullmatch(text)


def _judge(e, size, get):
    """The record from where the last look stopped. -> (shown, end, to, cut, prompt), or None = not read; prompt: its last
    line that says anything is a prompt (None: no such line in this look, what was found before stands). Places are counted in
    bytes printed; a record cut to its size bound, or with bytes lost to a full disk, has its file shorter than that."""
    cut = e.cut
    for _ in range(3):                                     # what it was cut by comes with the answer: asked again when that moved
        start = max(e.to, size - NEWS_TAIL, 0)
        r = get(max(0, start - cut), NEWS_TAIL * 2)
        if r.get("missing"):
            return None
        boot = next((b for b in r["info"] if b.get("n") == r["boot"]), {})
        if boot.get("off"):                                # not recorded for a while in this boot: nothing to judge by
            return size, size, size, cut, None
        now = int(boot.get("dropped") or 0) + int(boot.get("lost") or 0) - (_GAP if boot.get("dropped") else 0)
        if now == cut:
            break
        cut = now
    data, last = r["data"], r["next"] + cut                # counted from the back: a telnet console's option bytes are not in `data`
    if start > e.to:                                       # more than one look holds: the line it begins in is cut
        data = data[data.find(b"\n") + 1:]
    end, left, rest, prompt = e.end, len(data), b"", None
    for line in data.splitlines(True):
        left -= len(line)
        text = _ESC.sub(b"", line).strip()
        if text:
            prompt = bool(_IDLE.fullmatch(text))
        if not line.endswith((b"\n", b"\r")):
            rest = line
        elif says(line):
            end = last - left
    return last if rest and says(rest) else end, end, last - len(rest), cut, prompt


def news_end(lab_id, node, size, now=None):
    """How far the device's console has something to read: its record's length without the idle screen at its end. None =
    not known now, what was said before stands (another machine's record comes with its next heartbeat: a poll never waits
    on it). What could not be read is asked again after NEWS_RETRY_S."""
    key, now = (lab_id, int(node)), time.monotonic() if now is None else now
    with _news_lock:
        if len(_news) > 4096:
            _news.clear()
        e = _news.get(key)
        if e is None or size < e.size:                     # seen first, or a new boot: its record starts again
            e = _news[key] = _Judged()
        if size == e.size:
            return e.shown
        if e.busy:
            return None
        local = here(lab_id, node)
        if now < max(e.again, _news_off[0] if local else 0.0):
            return None
        e.busy = True

    def look():
        got = None
        try:
            got = _judge(e, size, (lambda o, n: read_local(lab_id, node, None, o, n, call=lambda q: conrecd.call(q, timeout=0.5))) if local else
                         (lambda o, n: read(lab_id, node, None, o, n)))
        except Exception:
            logging.getLogger("engine").exception("console news of %s/%s not read", str(lab_id)[:8], node)
        with _news_lock:
            e.busy = False
            if got:
                e.size, (e.shown, e.end, e.to, e.cut, prompt) = size, got
                e.prompt = e.prompt if prompt is None else prompt
                return e.shown
            e.again = now + NEWS_RETRY_S
            if local:
                _news_off[0] = e.again                     # one recorder for every device here: the others do not wait for it too
            return None
    if local:
        return look()
    threading.Thread(target=look, daemon=True, name="twinax-news").start()
    return None


def at_prompt(lab_id, node):
    """The device's console record, as last judged by news_end, ends at a prompt (a login, a shell): it has booted."""
    with _news_lock:
        e = _news.get((lab_id, int(node)))
        return bool(e and e.prompt)


def served(lab_id, node, target=None):
    """True when the device's console (the one at `target`, when several machines run it) is served by a recorder on the
    machine it runs on (its agent says so in its report): only then may the terminal ask that port for the boot so far. An
    older agent's console is the device itself."""
    cl = sys.modules.get("cluster")
    ctl = getattr(cl, "CTL", None) if cl else None
    if not ctl:
        return False
    mids = list(ctl.reports)
    if target:
        mid = _seat(lab_id, node, target)[1] or ctl._own_agent_id()
        mids = [mid] if mid in ctl.reports else mids       # no report of that machine: what the others say of this device
    return any(_runs(ctl, mid, lab_id, node).get("rec") for mid in mids)

"""Reading twinax's own logs on one machine, for the admin's log viewer: the journal of twinax's units and
twinax's own log files, with search and tail. The same code runs on the master (the service reads its machine) and in
each agent (the master asks it over the cluster's own connection), so every node's logs read alike.

    sources(files) -> [{"id", "name", "kind"}]
    read(source, lines, q, after, files) -> {"lines": [{"t", "unit", "prio", "text"}], "after": cursor}

`after` is where the last read ended (a journal cursor, or "<inode>:<offset>" of a file): reading with it returns only what
was written since, which is how the viewer tails. Nothing here writes anything.
"""
import collections, gzip
import json, os, re, shutil, subprocess

MAX_LINES, MAX_Q = 2000, 200
SCAN = 20000                                    # lines looked through for a search when journalctl cannot search itself
TAIL_BYTES = 8 << 20
# twinax's units on any machine; a glob is journalctl's own (fnmatch)
JOURNAL = (("service", "twinax service", ("twinax.service",)),
           ("agent", "machine agent", ("twinax-agent.service", "twinax-console.service", "twinax-agent.service")),
           ("devices", "devices", ("twinax-????????-*.service", "twinax-????????-*.scope")),
           ("updates", "updates and setup", ("twinax-update*.service", "twinax-agent-update*.service", "twinax-firstboot.service")))


class Bad(Exception):
    pass


def has_journal(which=shutil.which):
    return bool(which("journalctl"))


def sources(files=None, which=shutil.which):
    """What can be read here: the journal groups (where journalctl exists) and the given files {id: path} that exist."""
    out = [{"id": sid, "name": name, "kind": "journal"} for sid, name, _ in JOURNAL] if has_journal(which) else []
    for fid, p in sorted((files or {}).items()):
        if os.path.isfile(p):
            out.append({"id": fid, "name": os.path.basename(p), "kind": "file", "size": os.path.getsize(p)})
    return out


def _check(lines, q):
    try:
        n = int(lines or 200)
    except (TypeError, ValueError):
        raise Bad("lines must be a number")
    q = str(q or "")
    if len(q) > MAX_Q:
        raise Bad(f"the search text is longer than {MAX_Q} characters")
    return max(1, min(MAX_LINES, n)), q


def _journal(units, n, q, after, run):
    base = ["journalctl", "--no-pager", "-o", "json", "--output-fields=MESSAGE,_SYSTEMD_UNIT,UNIT,PRIORITY,SYSLOG_IDENTIFIER"]
    for u in units:
        base += ["-u", u]
    if after:
        if not re.fullmatch(r"[A-Za-z0-9=;_\-]{1,512}", after):
            raise Bad("bad position")
        base += ["--after-cursor", after]
    cmd = base + ["-n", str(n if not after else MAX_LINES)]
    grep = q and not after
    if grep:
        cmd += ["--case-sensitive=false", "--grep", re.escape(q)]
    p = run(cmd, capture_output=True, text=True, timeout=30)
    if grep and p.returncode and "pattern" in (p.stderr or "").lower():   # a journalctl built without pattern matching
        p = run(base + ["-n", str(SCAN)], capture_output=True, text=True, timeout=60)
        grep = False
    if p.returncode not in (0, 1):
        raise Bad((p.stderr or "").strip()[-200:] or "the journal could not be read")
    rows, cursor = [], after or None
    for line in (p.stdout or "").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        msg = e.get("MESSAGE")
        if isinstance(msg, list):                               # journald gives binary messages as byte lists
            msg = bytes(x for x in msg if isinstance(x, int) and 0 <= x < 256).decode("utf-8", "replace")
        cursor = e.get("__CURSOR") or cursor
        rows.append({"t": int(e.get("__REALTIME_TIMESTAMP") or 0) / 1e6, "unit": e.get("_SYSTEMD_UNIT") or e.get("UNIT")
                     or e.get("SYSLOG_IDENTIFIER") or "", "prio": int(e.get("PRIORITY") or 6), "text": str(msg or "")})
    if q and not grep:
        rows = [r for r in rows if q.lower() in r["text"].lower()]
    return {"lines": rows[-n:], "after": cursor}


def _file(path, n, q, after):
    try:
        st = os.stat(path)
    except OSError:
        raise Bad("that log file is gone")
    blob = None
    if path.endswith(".gz"):                              # a finished job's log, compressed by the rotation: read as the
        try:                                              # same log (audit 12-08, M96: it was no longer listed or read),
            tail = collections.deque()                    # to its very end, keeping its last TAIL_BYTES only: the first
            kept = 0                                      # 64 MB alone were read, and their end shown as the log's end,
            with gzip.open(path, "rb") as f:              # without the final error (Codex part 3, E24)
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    tail.append(chunk)
                    kept += len(chunk)
                    while kept - len(tail[0]) >= TAIL_BYTES:
                        kept -= len(tail.popleft())
            blob = b"".join(tail)
        except (OSError, EOFError):
            raise Bad("that log file cannot be read")
    size = len(blob) if blob is not None else st.st_size
    start = max(0, size - TAIL_BYTES)
    if after:
        m = re.fullmatch(r"(\d+):(\d+)", after)
        if not m:
            raise Bad("bad position")
        ino, off = int(m.group(1)), int(m.group(2))
        start = off if ino == st.st_ino and off <= size else 0     # rotated or cut: read it from its start
    if blob is not None:
        data = blob[start:]
    else:
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read(size - start)
    text = data.lstrip(b"\0").decode("utf-8", "replace")     # a log whose start the rotation freed in place reads as NULs there
    parts = text.split("\n")
    if parts and parts[-1] == "":
        parts.pop()
    if start and not after and parts:
        parts.pop(0)                                    # the first line of a tail window is cut
    rows = [{"t": st.st_mtime, "unit": os.path.basename(path), "prio": 6, "text": l.replace("\r", "")} for l in parts]
    if q:
        rows = [r for r in rows if q.lower() in r["text"].lower()]
    return {"lines": rows[-n:], "after": f"{st.st_ino}:{start + len(data)}"}


def read(source, lines=200, q="", after=None, files=None, run=subprocess.run, which=shutil.which):
    n, q = _check(lines, q)
    group = next((g for g in JOURNAL if g[0] == source), None)
    if group:
        if not has_journal(which):
            raise Bad("this machine keeps no journal")
        return _journal(group[2], n, q, after, run)
    p = (files or {}).get(source)
    if not p:
        raise Bad("no such log here")
    return _file(p, n, q, after)


def route_for(master_cn):
    """The agent's POST /l6g/logs for the master's log viewer: {"list": true} -> the sources, else a read."""
    def route(body, cn):
        if cn != master_cn:
            return 403, {"error": "only the master may do this"}
        try:
            if body.get("list"):
                return 200, {"sources": sources()}
            return 200, read(str(body.get("source") or ""), body.get("lines"), body.get("q"), body.get("after") or None)
        except Bad as e:
            return 400, {"error": str(e)}
    return route

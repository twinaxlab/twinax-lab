"""Decoded packet viewer: packet list and per-packet detail of a twinax capture, decoded by tshark.

GET /capture/packets?id=&offset=&limit=&filter=   rows (No, Time, Source, Destination, Protocol, Length, Info) + total
GET /capture/packet?id=&n=                        one packet: decoded layer tree + hex dump
tshark is always started with an argument list (never a shell); files come only from core.captures inside CAPDIR."""
import json, os, re, subprocess, threading, time

import core

TSHARK = "/usr/bin/tshark"
TIMEOUT = 10            # seconds per tshark run
MAX_ROWS = 100000       # rows kept per query; beyond it the answer says truncated
MAX_BYTES = 40 << 20    # stdout read from tshark for the list
MAX_DETAIL = 2 << 20
MAX_NODES = 3000
MAX_FILTER = 200
TTL = 5                 # seconds a list answer is reused, so scrolling and paging are instant
MAX_LIMIT = 500
FIELDS = ("frame.number", "frame.time_relative", "eth.src", "eth.dst", "ip.src", "ip.dst", "ipv6.src", "ipv6.dst",
          "_ws.col.Protocol", "frame.len", "_ws.col.Info")
HEX_LINE = re.compile(r"[0-9a-f]{4}  .*")
ID_OK = re.compile(r"[A-Za-z0-9._-]{1,120}")

_lock = threading.Lock()
_rows = {}      # (path, mtime_ns, size, filter) -> (expires, rows, truncated)
_valid = {}     # filter -> True once tshark accepted it


def _run(args, timeout=TIMEOUT):
    """-> (returncode, stdout bytes, stderr text, timed_out); stdout is kept even when tshark is cut off."""
    try:
        p = subprocess.run([TSHARK, *args], capture_output=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace"), False
    except subprocess.TimeoutExpired as e:
        return -1, e.stdout or b"", (e.stderr or b"").decode("utf-8", "replace"), True
    except FileNotFoundError:
        raise core.Fail(503, "tshark is not installed on the server")


def capture_path(cid):
    c = core.captures.get(cid or "")
    if not c or not ID_OK.fullmatch(cid):
        raise core.Fail(404, "no such capture")
    root = os.path.realpath(core.CAPDIR)
    path = os.path.realpath(c["file"])
    if os.path.dirname(path) != root or not os.path.isfile(path):
        raise core.Fail(404, "no such capture")
    return path


def check_filter(flt, path):
    if len(flt) > MAX_FILTER:
        raise core.Fail(400, f"filter is longer than {MAX_FILTER} characters")
    if any(ord(ch) < 32 for ch in flt):
        raise core.Fail(400, "filter contains control characters")
    if not flt or flt in _valid:
        return
    rc, _, err, timed = _run(["-n", "-r", path, "-c", "1", "-Y", flt, "-T", "fields", "-e", "frame.number"], timeout=5)
    if rc != 0 and not timed:
        msg = next((l.strip() for l in err.splitlines() if "tshark:" in l or "Error" in l or "expected" in l.lower()), "") \
            or err.strip() or "invalid display filter"
        raise core.Fail(400, msg.replace("tshark: ", "", 1)[:300])
    with _lock:
        if len(_valid) > 500:
            _valid.clear()
        _valid[flt] = True


def parse_rows(raw):
    rows = []
    for line in raw.decode("utf-8", "replace").splitlines():
        f = line.split("\t", len(FIELDS) - 1)
        if len(f) < len(FIELDS) or not f[0].isdigit():
            continue
        n, t, esrc, edst, s4, d4, s6, d6, proto, length, info = f
        rows.append({"no": int(n), "time": float(t) if t else 0.0, "src": s4 or s6 or esrc, "dst": d4 or d6 or edst,
                     "proto": proto, "len": int(length) if length.isdigit() else 0, "info": info})
        if len(rows) >= MAX_ROWS:
            break
    return rows


KEEP = 4                         # packet lists in memory at once, each up to 60 MB


def load_rows(path, flt):
    st = os.stat(path)
    key = (path, st.st_mtime_ns, st.st_size, flt)
    now = time.time()
    with _lock:
        hit = _rows.get(key)
        if hit and hit[0] > now:
            return hit[1], hit[2]
    args = ["-n", "-r", path, "-T", "fields", "-E", "separator=/t", "-E", "occurrence=f"]
    for f in FIELDS:
        args += ["-e", f]
    if flt:
        args += ["-Y", flt]
    rc, out, err, timed = _run(args)
    rows = parse_rows(out[:MAX_BYTES])
    if rc != 0 and not timed and not rows and err.strip():
        # a capture still being written can end mid-packet; that is fine as long as packets came out
        raise core.Fail(400, err.strip().splitlines()[-1][:300])
    truncated = timed or len(rows) >= MAX_ROWS or len(out) > MAX_BYTES
    with _lock:
        for k in [k for k in _rows if k[0] == path and k[3] == flt]:      # an older look at this growing file: 60 MB each (Duet B-322)
            _rows.pop(k, None)
        for k in list(_rows)[:max(0, len(_rows) - KEEP + 1)]:
            _rows.pop(k, None)
        _rows[key] = (time.time() + TTL, rows, truncated)
    return rows, truncated


def tick():
    """Lists nobody asks for any more go, the viewer closed or not."""
    now = time.time()
    with _lock:
        for k in [k for k, v in _rows.items() if v[0] <= now]:
            _rows.pop(k, None)


core.TICKS.append(tick)


def packets(cid, offset=0, limit=100, flt=""):
    flt = (flt or "").strip()
    try:
        offset, limit = max(0, int(offset)), max(1, min(MAX_LIMIT, int(limit)))
    except (TypeError, ValueError):
        raise core.Fail(400, "offset and limit must be numbers")
    path = capture_path(cid)
    check_filter(flt, path)
    rows, truncated = load_rows(path, flt)
    return {"rows": rows[offset:offset + limit], "total": len(rows), "offset": offset, "truncated": truncated}


def tree(value, name="", depth=0, budget=None):
    """tshark's JSON layer -> [{"k": label, "v": text or None, "c": children}], bounded in depth and size."""
    budget = budget if budget is not None else [MAX_NODES]
    out = []
    items = value.items() if isinstance(value, dict) else enumerate(value)
    for k, v in items:
        if budget[0] <= 0:
            break
        budget[0] -= 1
        if isinstance(v, (dict, list)) and depth < 8:
            out.append({"k": str(k), "v": None, "c": tree(v, str(k), depth + 1, budget)})
        else:
            out.append({"k": str(k), "v": str(v)[:500], "c": []})
    return out


def packet(cid, n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise core.Fail(400, "n must be a packet number")
    if n < 1:
        raise core.Fail(400, "n must be a packet number")
    path = capture_path(cid)
    sel = f"frame.number=={n}"
    rc, js, err, timed = _run(["-n", "-r", path, "-Y", sel, "-T", "json"])
    if timed:
        raise core.Fail(504, "tshark took too long")
    try:
        layers = (json.loads(js[:MAX_DETAIL] or b"[]") or [{}])[0].get("_source", {}).get("layers", {})
    except (ValueError, IndexError, AttributeError):
        layers = {}
    if not layers:
        raise core.Fail(404, "no such packet")
    layers = {k: v for k, v in layers.items() if not k.endswith("_raw")}
    _, hx, _, _ = _run(["-n", "-r", path, "-Y", sel, "-x"])
    hexdump = "\n".join(l for l in hx.decode("utf-8", "replace").splitlines() if HEX_LINE.fullmatch(l))
    return {"n": n, "layers": [{"k": k, "v": None, "c": tree(v)} for k, v in layers.items()], "hex": hexdump}


def _mine(c):
    """A capture's packets are its owner's and the admins' only, as its file is (audit CB-28; review 6 round 2, item 5)."""
    core._cap_found()
    core._cap_mine(c.user, c.q.get("id") or "")


def r_packets(c):
    q = c.q
    _mine(c)
    return packets(q.get("id"), q.get("offset") or 0, q.get("limit") or 100, q.get("filter") or "")


def r_packet(c):
    _mine(c)
    return packet(c.q.get("id"), c.q.get("n"))


core.EXTRA_ROUTES[("GET", "/capture/packets")] = r_packets
core.EXTRA_ROUTES[("GET", "/capture/packet")] = r_packet

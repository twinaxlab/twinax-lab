"""The control link over MPTCP when the kernel has it (cluster plan 7, spec 5.14): a member with two links (Wi-Fi and
cable, cable and phone) keeps its one connection to the master when a link drops: no reconnect, no "unreachable".

Both ends fall back to plain TCP by themselves (an old kernel, a path that strips the option), so nothing is required.
For a second path the kernel must know this machine's other addresses: each address whose interface can route to the
master becomes a "subflow" endpoint. Endpoints only matter to MPTCP sockets; the ones made here are recorded and
removed again (host.py's restore file). Python 3.10+ stdlib only."""
import ipaddress, re, socket, struct

IPPROTO_MPTCP = getattr(socket, "IPPROTO_MPTCP", 262)
SOL_MPTCP, MPTCP_INFO = 284, 1
MAX_ENDPOINTS = 4


def usable(family=socket.AF_INET, kind=socket.SOCK_STREAM):
    """An MPTCP socket that takes TCP_NODELAY, else None. Older kernels (5.15 here) make MPTCP sockets but refuse that option
    (EOPNOTSUPP), and http.client sets it on every connection it opens: there every connection to the master failed right
    after its connect, and the agent never reached its master (found on Ubuntu 22.04, kernel 5.15, 12-12). The socket
    is asked, never the kernel's version."""
    try:
        s = socket.socket(family, kind, IPPROTO_MPTCP)
    except OSError:
        return None
    try:
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return s
    except OSError:
        s.close()
        return None


def create_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """socket.create_connection, MPTCP first. Only a kernel that cannot make the socket falls back to TCP here; a
    connection that fails is a failure for TCP too (never a second wait)."""
    host, port = address
    err = None
    for af, kind, _, _, sa in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        s = None
        try:
            s = usable(af, kind) or socket.socket(af, kind)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                s.settimeout(timeout)
            if source_address:
                s.bind(source_address)
            s.connect(sa)
            return s
        except OSError as e:
            err = e
            if s is not None:
                s.close()
    raise err or OSError("getaddrinfo returned nothing")


def listener(family=socket.AF_INET):
    """A listening-capable stream socket: MPTCP when possible (it serves plain TCP clients too), else None."""
    return usable(family)


def extra_paths(sock):
    """How many extra paths the connection has now; None when it is plain TCP (never was MPTCP, or fell back)."""
    try:
        return struct.unpack_from("B", sock.getsockopt(SOL_MPTCP, MPTCP_INFO, 8))[0]
    except (OSError, AttributeError, struct.error):
        return None


def _carries(sh, dev, master):
    """True when `dev` has a route of its own that covers the master (its subnet, the master itself, or a default route):
    only then can a path from that interface's address reach it. (Asking the kernel for a route "out of dev" proves
    nothing: it answers for any interface.)"""
    rc, out = sh(["ip", "-4", "route", "show", "table", "all", "dev", dev])
    try:
        ip = ipaddress.ip_address(master)
    except ValueError:
        return False
    for line in out.splitlines() if rc == 0 else ():
        tok = line.split()
        if not tok or tok[0] in ("local", "broadcast", "multicast", "anycast", "unreachable", "blackhole", "prohibit"):
            continue
        if tok[0] == "default":
            return True
        try:
            if ip in ipaddress.ip_network(tok[0], strict=False):
                return True
        except ValueError:
            pass
    return False


def endpoints(sh, master, mine=(), skip=()):
    """Make this machine's addresses that can route to `master` subflow endpoints; remove the ones of `mine` (made here
    before) whose address is gone. -> the list of addresses that are ours now. sh(cmd) -> (rc, out)."""
    rc, out = sh(["ip", "mptcp", "endpoint", "show"])
    if rc != 0:
        return list(mine)                                   # no MPTCP tooling: nothing changes
    have = {m.group(1): m.group(2) for m in re.finditer(r"^(\d+\.\d+\.\d+\.\d+) id (\d+)", out, re.M)}
    rc, out = sh(["ip", "-4", "-o", "addr", "show", "scope", "global", "up"])
    now = {}
    for line in out.splitlines() if rc == 0 else ():
        m = re.match(r"\d+:\s+([^:@\s]+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/", line)
        if m and not any(rx.fullmatch(m.group(1)) for rx in skip):
            now[m.group(2)] = m.group(1)
    ours = [a for a in mine if a in have]
    for a in [a for a in ours if a not in now or not _carries(sh, now[a], master)]:   # the address left, or cannot reach the master (any more)
        sh(["ip", "mptcp", "endpoint", "delete", "id", have[a]])
        ours.remove(a); have.pop(a)
    for a, dev in sorted(now.items()):
        if a in have or len(have) + 1 > MAX_ENDPOINTS:
            continue                                        # already an endpoint (ours or the user's own): left as it is
        if not _carries(sh, dev, master):
            continue                                        # this interface cannot carry the control link
        if sh(["ip", "mptcp", "endpoint", "add", a, "dev", dev, "subflow"])[0] == 0:
            ours.append(a); have[a] = "?"
    return ours


def remove(sh, mine):
    """Delete the endpoints made here (package removal)."""
    rc, out = sh(["ip", "mptcp", "endpoint", "show"])
    have = {m.group(1): m.group(2) for m in re.finditer(r"^(\d+\.\d+\.\d+\.\d+) id (\d+)", out, re.M)} if rc == 0 else {}
    for a in mine:
        if a in have:
            sh(["ip", "mptcp", "endpoint", "delete", "id", have[a]])

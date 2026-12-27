"""The SSH console server (F26, release order G step 2): `ssh -p 2222 <account>@<server>` with the account's own password,
then `list` and `open <lab>/<device>`: a running device's serial console in any terminal program (PuTTY, SecureCRT, a shell),
with no browser and nothing changed on the device. Ctrl+] goes back to the `twinax>` prompt, as in telnet.

It is the browser console's path without the browser: the same sign-in (the same password check and the same wait after
failed tries), the same rule for which labs an account may use (policy.decide: folder lock, account dates, the fresh
install's default password, rights per lab), the same console address (term.console_address, on whichever machine runs
the device) and the same replay of the current boot. A running lab is used where it runs, as a person who opens another's
running lab in the app joins it. Built on asyncssh (python3-asyncssh, the distributions' own package): without it the server
runs as before and says once that this console is off. Only consoles: no shell, no port forwarding, no file transfer.
"""
import asyncio, logging, os, posixpath, threading, time

import core

PORT = int(os.environ.get("TWINAX_SSH_PORT") or 2222)
KEY = os.path.join(core.DATA, "ssh", "host_ed25519")
ESCAPE = 0x1d                                     # Ctrl+]
STATE = {"on": False, "port": PORT, "why": "not started"}
USERS = {}                                        # connection -> the account it signed in as (the stored name)
log = logging.getLogger("twinax.ssh")
HELP = ("Commands:\r\n"
        "  list                 the running labs you may use and their devices\r\n"
        "  open <lab>/<device>  the device's console (a lab by its name or /folder/name, a device by name or number);\r\n"
        "                       Ctrl+] comes back here\r\n"
        "  exit                 sign out\r\n")


# ------------------------------------------------------------------ what an account may open (no SSH in here: tested alone)
def account(username):
    """The account as the API knows it: username, folder, tenant (its pod), role."""
    import accounts
    u = accounts.user(username) or {}
    return {"username": u.get("username") or username, "folder": u.get("folder") or "/", "tenant": str(u.get("pod") or 0),
            "role": u.get("role") or "user"}


def allowed(acct, lab):
    """(may, why): may this account use this lab's consoles? The API's own judge, as a console's GET would be."""
    try:
        import policy
    except ImportError:
        return True, ""
    ok, why = policy.decide(acct["username"], acct["folder"], acct["tenant"], "GET", "/api/labs" + lab, None)
    if ok and hasattr(policy, "lab_right"):
        ok = policy.lab_right(acct["username"], lab, "run")
        why = "" if ok else "you were not given this lab's consoles"
    return ok, why


def visible(acct, rows=None, paths=None, nodes=None):
    """The running devices this account may open: [{"lab", "lab_id", "node", "name", "tenant"}], by lab then number."""
    rows = core.running_rows() if rows is None else rows
    ids = sorted({r["lab_id"] for r in rows})
    paths = core.lab_paths(ids) if paths is None else paths
    nodes = nodes or core.lab_nodes
    out, judged = [], {}
    for r in rows:
        lab = paths.get(r["lab_id"])
        if not lab or r.get("tenant") is None:
            continue
        if lab not in judged:
            judged[lab] = allowed(acct, lab)[0]
        if not judged[lab]:
            continue
        a = nodes(lab).get(str(r["node"])) or {}
        out.append({"lab": lab, "lab_id": r["lab_id"], "node": int(r["node"]), "name": a.get("name") or f"node{r['node']}",
                    "tenant": int(r["tenant"])})
    return sorted(out, key=lambda d: (d["lab"], d["node"]))


def short(lab):
    """A lab as it is typed: its path without the file ending."""
    return lab[:-5] if lab.endswith(".yaml") else lab


def resolve(devs, target):
    """The one device a typed target names -> (device, None) or (None, a sentence). <lab>/<device>, /folder/lab/<device>
    or a device alone; a lab by its whole path or its last part; a device by its name (any case) or its number."""
    t = str(target or "").strip()
    if not t:
        return None, "say which device: open <lab>/<device>"
    lab_part, _, dev = t.rpartition("/")
    if lab_part:
        want = short(lab_part if lab_part.startswith("/") else "/" + lab_part)
        labs = {d["lab"] for d in devs if short(d["lab"]) == want} or \
               {d["lab"] for d in devs if posixpath.basename(short(d["lab"])) == lab_part.strip("/")}
        if not labs:
            return None, f"no running lab of yours is called {lab_part}: type list"
        if len(labs) > 1:
            return None, f"{lab_part} names {len(labs)} labs: " + ", ".join(sorted(short(x) for x in labs))
        devs = [d for d in devs if d["lab"] in labs]
    hit = [d for d in devs if d["name"].lower() == dev.lower()] or [d for d in devs if dev.isdecimal() and d["node"] == int(dev)]
    if not hit:
        return None, f"no running device {dev} " + (f"in {short(devs[0]['lab'])}" if lab_part and devs else "in your labs") + ": type list"
    if len(hit) > 1:
        return None, f"{dev} is in {len(hit)} labs: open " + " or open ".join(f"{short(d['lab'])}/{dev}" for d in hit)
    return hit[0], None


def listing(devs):
    if not devs:
        return "No lab of yours is running. Start one in the app, then type list.\r\n"
    out, lab = [], None
    for d in devs:
        if d["lab"] != lab:
            lab = d["lab"]
            out.append(short(lab))
        out.append(f"  {d['node']:>3}  {d['name']}")
    return "\r\n".join(out) + "\r\n"


def strip_iac(buf):
    """(data, rest) of a telnet stream: negotiations dropped, a doubled 0xff is one data byte; `rest` is a sequence cut by the
    read's end, kept for the next read (never shown as text, never lost)."""
    out, i, n = bytearray(), 0, len(buf)
    while i < n:
        j = buf.find(b"\xff", i)
        if j < 0:
            out += buf[i:]
            break
        out += buf[i:j]
        if j + 1 >= n:
            return bytes(out), buf[j:]
        c = buf[j + 1]
        if c == 0xff:
            out.append(0xff)
            i = j + 2
        elif 0xfb <= c <= 0xfe:
            if j + 2 >= n:
                return bytes(out), buf[j:]
            i = j + 3
        elif c == 0xfa:
            k = buf.find(b"\xff\xf0", j + 2)
            if k < 0:
                return bytes(out), buf[j:] if n - j < 4096 else b""     # a runaway sub-negotiation is dropped, never held
            i = k + 2
        else:
            i = j + 2                                  # a two-byte command (NOP, GA, ...)
    return bytes(out), b""


class Line:
    """A typed line from raw keys: echo, backspace, Ctrl+C (an empty line), Ctrl+D or Ctrl+] alone (sign out). feed(bytes) ->
    (echo bytes, [complete lines]); a line None = sign out."""
    def __init__(self, echo=True):
        self.buf, self.echo, self.key = bytearray(), echo, ""      # key: how far into an arrow or function key's bytes

    def feed(self, data):
        say, lines = bytearray(), []
        for b in data:
            # an arrow key is ESC [ A: its letters were typed into the line (final audit, Duet B-616)
            was, self.key = self.key, ""
            if b == 27:
                self.key = "esc"
                continue
            if was == "esc" and b in (0x5B, 0x4F):                       # [ or O
                self.key = "[" if b == 0x5B else "O"
                continue
            if was in ("[", "O") and b >= 32:
                self.key = "[" if was == "[" and not 0x40 <= b <= 0x7E else ""
                continue
            if b in (13, 10):
                if b == 10 and getattr(self, "_cr", False):
                    self._cr = False
                    continue
                self._cr = b == 13
                lines.append(self.buf.decode("utf-8", "replace"))
                self.buf.clear()
                say += b"\r\n"
                continue
            self._cr = False
            if b in (8, 127):
                if self.buf:
                    self.buf.pop()
                    say += b"\b \b"
            elif b == 3:
                self.buf.clear()
                say += b"^C\r\n"
                lines.append("")
            elif b in (4, ESCAPE) and not self.buf:
                lines.append(None)
            elif b >= 32 and len(self.buf) < 512:
                self.buf.append(b)
                say.append(b)
        return (bytes(say) if self.echo else b""), lines


# ------------------------------------------------------------------ the server
def _run(fn, *a):
    return asyncio.get_running_loop().run_in_executor(None, fn, *a)


def _sign_in(addr, username, password):
    """The account's stored name when the password is its own and the account may sign in now, else None. The API's own
    check, its wait after failed tries and its journal line."""
    import accounts
    from eveapi import api
    now, name = time.monotonic(), str(username)[:64]
    if api.signin_wait(addr, name.casefold(), now):
        for a, n, how in api.refused_lines(addr, name, now):
            api.signin_said(accounts, a, n, how)
        return None
    for a, n, how in api.refused_done(addr):
        api.signin_said(accounts, a, n, how)
    u = accounts.verify(name, str(password))
    if u is None:
        api.signin_failed(addr, name.casefold(), now)
        api.signin_said(accounts, addr, name, "failed (ssh)")
        return None
    with api.FAILS_LOCK:
        api.FAILS.pop((addr, name.casefold()), None)
    if not accounts.account_valid(u["username"]):
        return None
    api.signin_said(accounts, addr, u["username"], "ok (ssh)")
    return u["username"]


async def _typed(proc):
    """What the client typed next. asyncssh raises a resized window, a signal and a break out of the read: a resize ended
    the session (final audit, Duet B-601). A break has no one to go to: no
    device here has a boot ROM that waits for one."""
    import asyncssh
    while True:
        try:
            return await proc.stdin.read(4096)
        except (asyncssh.TerminalSizeChanged, asyncssh.SignalReceived, asyncssh.BreakReceived):
            pass


async def _console(proc, dev, keys):
    """The device's console until it closes, Ctrl+] is typed or the SSH session ends. -> False when the session ended."""
    import term
    out = proc.stdout
    host, port, why = await _run(term.console_address, dev["lab_id"], str(dev["node"]), str(dev["tenant"]))
    if not why and host == "127.0.0.1" and not await _run(term._on_an_agent, dev["lab_id"], str(dev["node"])):
        why = f"{dev['name']} is stopped. Start it to use its console."
    if why:
        out.write(f"{why}\r\n".encode())
        return True
    try:
        rd, wr = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
    except (OSError, asyncio.TimeoutError):
        out.write(f"The console of {dev['name']} does not answer.\r\n".encode())
        return True
    out.write(f"Connected to {dev['name']} ({short(dev['lab'])}). Ctrl+] comes back to twinax>.\r\n".encode())
    try:
        import conrecm
        if await _run(conrecm.served, dev["lab_id"], str(dev["node"])):
            wr.write(conrecm.REPLAY)                     # the current boot from its first line, as in the app
    except Exception:
        pass

    async def down():
        rest = b""
        while True:
            got = await rd.read(65536)
            if not got:
                return
            data, rest = strip_iac(rest + got)
            if data:
                out.write(data)
                try:
                    await out.drain()                # a terminal that stopped reading stops this too, never the server's memory
                except OSError:
                    return

    pump = asyncio.ensure_future(down())
    alive, closed = True, False
    try:
        while not pump.done():
            read = asyncio.ensure_future(_typed(proc))
            await asyncio.wait({read, pump}, return_when=asyncio.FIRST_COMPLETED)
            if not read.done():
                read.cancel()
                closed = True                            # the device's side ended (stopped, restarted)
                break
            data = read.result()
            if not data:                                 # the SSH session ended
                alive = False
                break
            cut = data.find(bytes([ESCAPE]))
            if cut >= 0:
                keys.extend(data[cut + 1:])              # typed after Ctrl+]: the prompt's
                if cut:
                    wr.write(data[:cut].replace(b"\xff", b"\xff\xff"))
                break
            wr.write(data.replace(b"\xff", b"\xff\xff"))
            await wr.drain()
    finally:
        pump.cancel()
        wr.close()
    if alive:
        out.write(f"\r\nThe console of {dev['name']} closed.\r\n".encode() if closed else b"\r\n")
    return alive


async def _command(proc, acct, line, keys):
    """One typed line -> False to sign out."""
    out = proc.stdout
    word, _, rest = line.strip().partition(" ")
    word = word.lower()
    if word in ("", ):
        return True
    if word in ("exit", "quit", "logout"):
        return False
    if word in ("help", "?"):
        out.write(HELP.encode())
    elif word in ("list", "ls"):
        out.write(listing(await _run(visible, acct)).encode())
    elif word in ("open", "connect"):
        dev, why = resolve(await _run(visible, acct), rest)
        if why:
            out.write(f"{why}\r\n".encode())
            return True
        return await _console(proc, dev, keys)
    else:
        out.write(f"{word}: not a command here (help lists them)\r\n".encode())
    return True


async def handle(proc):
    conn = proc.channel.get_connection()
    name = USERS.get(conn)
    if not name:
        proc.exit(1)
        return
    acct = await _run(account, name)
    keys = bytearray()                                    # what was typed after a Ctrl+], for the prompt
    try:
        if proc.command:                                  # ssh ... server "open lab/R1": that one command, then out
            await _command(proc, acct, proc.command, keys)
            proc.exit(0)
            return
        echo = bool(proc.get_terminal_type())
        proc.stdout.write(f"twinax lab console server. Signed in as {acct['username']}. Type help.\r\n".encode())
        typed = Line(echo)
        while True:
            proc.stdout.write(b"twinax> ")
            lines = []
            while not lines:
                data = bytes(keys) if keys else await _typed(proc)
                keys.clear()
                if not data:
                    proc.exit(0)
                    return
                said, lines = typed.feed(data)
                if said:
                    proc.stdout.write(said)
            for i, line in enumerate(lines):
                if line is None or not await _command(proc, acct, line, keys):
                    proc.stdout.write(b"Signed out.\r\n")
                    proc.exit(0)
                    return
                if i < len(lines) - 1:
                    proc.stdout.write(b"twinax> ")
    except Exception as e:                                  # one session's fault never reaches another or the service
        if not isinstance(e, (ConnectionError, BrokenPipeError)):
            log.exception("ssh console session of %s", name)
        try:
            proc.exit(1)
        except Exception:
            pass


def host_key(asyncssh):
    """This server's own key, made once (0600 in a 0700 folder) and kept: clients remember it."""
    if not os.path.exists(KEY):
        os.makedirs(os.path.dirname(KEY), mode=0o700, exist_ok=True)
        tmp = f"{KEY}.{os.getpid()}.tmp"
        key = asyncssh.generate_private_key("ssh-ed25519")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key.export_private_key())
        os.replace(tmp, KEY)
    return KEY


def start(port=PORT, host=""):
    """The server in a thread of its own; said once in the journal when it cannot start (no asyncssh, the port taken)."""
    try:
        import asyncssh
    except ImportError:
        STATE.update(on=False, why="python3-asyncssh is not installed")
        print("SSH console server off: python3-asyncssh is not installed", flush=True)
        return None

    class Server(asyncssh.SSHServer):
        def connection_made(self, conn):
            self.conn = conn
            peer = conn.get_extra_info("peername") or ("",)
            self.addr = str(peer[0])

        def connection_lost(self, exc):
            USERS.pop(getattr(self, "conn", None), None)

        def begin_auth(self, username):
            return True

        def password_auth_supported(self):
            return True

        async def validate_password(self, username, password):
            name = await _run(_sign_in, self.addr, username, password)
            if name:
                USERS[self.conn] = name
            return bool(name)

    ready = threading.Event()

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            key = host_key(asyncssh)
            loop.run_until_complete(asyncssh.create_server(
                Server, host, port, server_host_keys=[key], process_factory=handle, encoding=None, line_editor=False,
                allow_pty=True, x11_forwarding=False, agent_forwarding=False, sftp_factory=None, login_timeout=60, keepalive_interval=30))
        except Exception as e:
            STATE.update(on=False, why=f"port {port}: {e}")
            print(f"SSH console server off: {e}", flush=True)
            ready.set()
            return
        STATE.update(on=True, port=port, why="")
        ready.set()
        loop.run_forever()

    threading.Thread(target=run, daemon=True, name="ssh-console").start()
    ready.wait(10)
    return STATE


def r_state(c):
    """GET /ssh -> {"on", "port", "why", "user"}: what the app shows (Automation > Command line) and how to reach it."""
    return {**STATE, "user": c.user.get("username", "")}


core.EXTRA_ROUTES[("GET", "/ssh")] = r_state

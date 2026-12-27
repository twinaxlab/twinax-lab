"""The host's outbound proxy, set at first boot or from the admin page. One setting, applied to everything on
this machine that goes out to the internet, by what the machine has (caps):

  - twinax's own services (systemd drop-ins: Environment=http_proxy/https_proxy/no_proxy) and the running service itself
    (image downloads, Docker Hub pulls, release checks use Python's standard proxy variables);
  - the package manager: apt (apt.conf.d) or dnf/yum (a marked block in its main config), where present;
  - login shells (/etc/environment, a marked block).

Every file twinax changes is changed inside its own marked block or file, so turning the proxy off removes exactly that.
The proxy's password (when the URL carries one) is kept in a 0600 file and never shown back: the page sees host and port.
Credentials go only into root-only files (review 12-05): the service drop-ins and apt's file (0600), dnf5's own drop-in
(0600); /etc/environment and dnf.conf/yum.conf are world-readable, so they get the proxy without its user and password
(dnf4/yum with a password: no line at all, so twinax's own package runs take the proxy, password included, from their
service's environment). A user or password may not hold quotes, backslashes, `%`, spaces or control characters, which no target
file quotes the same way; systemd drop-ins write any `%` as `%%`.
"""
import json, os, re, subprocess, urllib.parse

STATE = os.environ.get("TWINAX_STATE", "/var/lib/twinax")
UNITS = ("twinax.service", "twinax-agent.service")
BEGIN, END = "# twinax proxy: begin (set by twinax lab, changed from its admin page)", "# twinax proxy: end"
DEFAULT_NO_PROXY = "localhost,127.0.0.1,::1"
CRED = r'[^\s/@:"\\%#?\x00-\x1f\x7f]'                   # what a proxy's user and password may hold (# and ? end a URL's
                                                        # address part: urlsplit cut the account there, audit 12-13 E1b-05)
URL_OK = re.compile(rf"^https?://({CRED}+(:{CRED.replace(':', '')}*)?@)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9][A-Za-z0-9.\-]{{0,252}}):\d{{1,5}}/?\Z")
NO_PROXY_OK = re.compile(r"^[A-Za-z0-9.,*:/\-\[\] ]{0,1000}\Z")


class Bad(Exception):
    pass


def refuse_ranges(no_proxy):
    """A range or a wildcard in the list is taken by some programs and not by twinax's own downloads (Python's rule: whole
    names and endings), so a new list never holds one (Duet E-205); one saved before still counts as it did."""
    odd = [x.strip() for x in str(no_proxy or "").split(",") if "/" in x or "*" in x]
    if odd:
        raise Bad(f"the list of addresses reached without the proxy takes names, .endings and single addresses, not {', '.join(odd[:3])}")


def _file(root):
    return os.path.join(root or "/", STATE.lstrip("/"), "proxy.json")


def check(url, no_proxy=None):
    url, no_proxy = (url or "").strip(), (no_proxy if no_proxy is not None else DEFAULT_NO_PROXY).strip()
    if url and not URL_OK.match(url):
        raise Bad("the proxy must look like http://proxy.example:3128 (http or https, a name or address, and a port; a user and"
                  " password without spaces, quotes, backslashes or %)")
    if url and not 1 <= int(url.rstrip("/").rsplit(":", 1)[1]) <= 65535:
        raise Bad("the proxy's port must be 1 to 65535")
    if not NO_PROXY_OK.match(no_proxy):
        raise Bad("the list of addresses reached without the proxy may hold names, addresses and commas only")
    kept = [x.strip() for x in no_proxy.split(",") if x.strip()]
    # this server's own address is always reached directly: the service's health checks fetch its own status page, and
    # a list typed without it sent them to the proxy (the watchdog then restarted a healthy service; second pass 12-08, P-30)
    kept += [x for x in DEFAULT_NO_PROXY.split(",") if x not in kept]
    return url.rstrip("/"), ",".join(kept)


def get(root=None):
    try:
        with open(_file(root)) as f:
            d = json.load(f)
        url, no_proxy = check(str(d.get("url") or ""), str(d.get("no_proxy") or DEFAULT_NO_PROXY))   # a file saved under an
        return {"url": url, "no_proxy": no_proxy}                         # older rule is never written into the units as is
    except (OSError, ValueError, AttributeError, Bad):
        return {"url": "", "no_proxy": DEFAULT_NO_PROXY}


def public(root=None):
    """What the page shows: the proxy without its password."""
    d = get(root)
    u = urllib.parse.urlsplit(d["url"]) if d["url"] else None
    shown = bare(d["url"]) if u and u.hostname else ""        # an IPv6 address keeps its brackets
    return {"url": shown, "user": urllib.parse.unquote(u.username or "") if u else "", "has_password": bool(u and u.password), "no_proxy": d["no_proxy"]}


def _block(path, lines, root):
    """Replace twinax's marked block in `path` by `lines` (none: the block goes). A missing file is created only for lines."""
    p = os.path.join(root or "/", path.lstrip("/"))
    try:
        with open(p) as f:
            text = f.read()
    except FileNotFoundError:
        text = None
    if not lines and BEGIN not in (text or ""):
        return False
    body = re.sub(rf"\n?{re.escape(BEGIN)}\n.*?{re.escape(END)}\n?", "\n", text or "", flags=re.S).rstrip("\n")
    if lines:
        body = (body + "\n" if body else "") + "\n".join([BEGIN, *lines, END])
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".twinax-part"
    with open(tmp, "w") as f:
        f.write(body + "\n" if body else "")
    if text is not None:
        st = os.stat(p)
        os.chmod(tmp, st.st_mode & 0o7777)
    os.replace(tmp, p)
    return True


def bare(url):
    """The proxy URL without its user and password: what a world-readable file may hold."""
    u = urllib.parse.urlsplit(url)
    return f"{u.scheme}://{u.netloc.rsplit('@', 1)[-1]}" if url else ""


def _systemd(value):
    """A KEY=value line of a unit's EnvironmentFile: the value in double quotes, with what systemd's double quotes take
    as special escaped (\\ " $ `: a password holding them reaches the service as written; no specifiers there: % stays)."""
    k, _, v = value.partition("=")
    return k + '="' + re.sub(r'([\\"$`])', r"\\\1", v) + '"'


def _root_only(p, text):
    fd = os.open(p + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.chmod(p + ".part", 0o600)                                         # an old .part left by a crash keeps its mode otherwise
    os.replace(p + ".part", p)


def _dnf5(url, root):
    """dnf5 reads drop-ins from /etc/dnf/libdnf5.conf.d: twinax's file there is root-only, so it may hold the password.
    -> True when this machine runs dnf5 (the file was written or removed), False otherwise."""
    d = os.path.join(root or "/", "etc/dnf/libdnf5.conf.d")
    if not (os.path.isdir(d) or os.path.exists(os.path.join(root or "/", "usr/bin/dnf5"))):
        return False
    p = os.path.join(d, "90-twinax-proxy.conf")
    if url:
        os.makedirs(d, exist_ok=True)
        u = urllib.parse.urlsplit(url)
        lines = ["[main]", f"proxy={bare(url)}"]
        if u.username:
            lines += [f"proxy_username={urllib.parse.unquote(u.username)}", f"proxy_password={urllib.parse.unquote(u.password or '')}"]
        _root_only(p, "\n".join(lines) + "\n")
    elif os.path.exists(p):
        os.unlink(p)
    return True


def _dnf_block(path, url, root):
    """dnf/yum read `proxy=` from their [main] section: twinax's lines go right under it."""
    p = os.path.join(root or "/", path.lstrip("/"))
    if not os.path.exists(p):
        return False
    with open(p) as f:
        was = f.read()
    text = re.sub(rf"{re.escape(BEGIN)}\n.*?{re.escape(END)}\n", "", was, flags=re.S)
    if url:
        text = re.sub(r"(?m)^\[main\]\s*\n", lambda m: m.group(0) + f"{BEGIN}\nproxy={url}\n{END}\n", text, count=1)
    if text == was:
        return True
    with open(p + ".twinax-part", "w") as f:
        f.write(text)
    os.chmod(p + ".twinax-part", os.stat(p).st_mode & 0o7777)
    os.replace(p + ".twinax-part", p)
    return True


def apply(url, no_proxy=None, root=None, run=subprocess.run, environ=os.environ):
    """Set (url) or remove ("") the host's proxy. -> list of what was changed."""
    url, no_proxy = check(url, no_proxy)
    did = []
    f = _file(root)
    os.makedirs(os.path.dirname(f), exist_ok=True)
    fd = os.open(f + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"url": url, "no_proxy": no_proxy}, fh)
    os.replace(f + ".part", f)
    env = [f"http_proxy={url}", f"https_proxy={url}", f"HTTP_PROXY={url}", f"HTTPS_PROXY={url}",
           f"no_proxy={no_proxy}", f"NO_PROXY={no_proxy}"] if url else []
    for unit in UNITS:
        d = os.path.join(root or "/", "etc/systemd/system", unit + ".d")
        p, envf = os.path.join(d, "twinax-proxy.conf"), os.path.join(d, "twinax-proxy.env")
        # the values in a root-only file the unit reads: `Environment=` lines are shown to any local user by `systemctl
        # show`, a password with them (audit 12-13, E1b-12). systemd reads only *.conf here as drop-ins
        later = "" if unit == "twinax.service" else " (taken at its next restart)"   # this process has it already
        if url:
            os.makedirs(d, exist_ok=True)
            _root_only(envf, "".join(_systemd(e) + "\n" for e in env))
            _root_only(p, f"[Service]\nEnvironmentFile=-/{os.path.relpath(envf, root or '/')}\n")
            did.append(f"{unit}: proxy set{later}")
        elif os.path.exists(p) or os.path.exists(envf):
            for f_ in (p, envf):
                if os.path.exists(f_):
                    os.unlink(f_)
            did.append(f"{unit}: proxy removed{later}")
    apt = os.path.join(root or "/", "etc/apt/apt.conf.d")
    if os.path.isdir(apt):
        p = os.path.join(apt, "90twinax-proxy")
        if url:
            _root_only(p, f'Acquire::http::Proxy "{url}";\nAcquire::https::Proxy "{url}";\n')     # root-only: may hold a password
            did.append("apt: proxy set")
        elif os.path.exists(p):
            os.unlink(p)
            did.append("apt: proxy removed")
    if _dnf5(url, root):
        did.append(f"dnf: proxy {'set' if url else 'removed'}")
        url_dnf = ""                                                     # dnf.conf keeps no line of twinax's on dnf5
    else:
        url_dnf = bare(url) if url == bare(url) else ""                  # dnf.conf is world-readable: never a password there
    for conf in ("etc/dnf/dnf.conf", "etc/yum.conf"):
        if _dnf_block(conf, url_dnf, root):
            if url_dnf or not url:
                did.append(f"{os.path.basename(conf)}: proxy {'set' if url_dnf else 'removed'}")
            break
    pub = [f"http_proxy={bare(url)}", f"https_proxy={bare(url)}", f"HTTP_PROXY={bare(url)}", f"HTTPS_PROXY={bare(url)}",
           f"no_proxy={no_proxy}", f"NO_PROXY={no_proxy}"] if url else []
    if _block("/etc/environment", pub, root):                           # world-readable: the proxy without its password
        did.append("login shells: proxy " + ("set" if url else "removed"))
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "no_proxy", "NO_PROXY"):
        if url:
            environ[k] = no_proxy if k.lower() == "no_proxy" else url
        else:
            environ.pop(k, None)
    if not root or root == "/":
        try:
            run(["systemctl", "daemon-reload"], capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass
    return did


def load_into(environ=os.environ, root=None):
    """At the service's start: the saved proxy into this process (its drop-in does it too after a restart)."""
    d = get(root)
    if d["url"]:
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            environ.setdefault(k, d["url"])
        environ.setdefault("no_proxy", d["no_proxy"])
        environ.setdefault("NO_PROXY", d["no_proxy"])

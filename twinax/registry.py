#!/usr/bin/env python3
"""Container images without a container engine: pulled from a registry, kept as files, flattened into one archive.

twinax's container builder runs a container from its image's files as one archive (ctrimage.ensure, agent/ctr.py). This
module is where those files come from on a server that has no Docker: it speaks the registries' own protocol (the OCI
distribution API, as Docker Hub and every other registry serve it), written from the OCI distribution and image
specifications and Docker's public registry documentation.

    S = Store(root)
    S.pull("alpine:3.20", say=print)     the image for this machine's processor: manifest, config, layers, each checked
                                         against its sha256; -> {"name", "id", "new"}
    S.inspect("alpine:3.20")             {"Id": "sha256:...", "Config": {...}, ...} as an engine answers, or None
    S.export("alpine:3.20", "out.tar")   the image's files as one archive, as `docker export` of a new container gives them
    S.images() / S.remove(name) / S.load(tar) / search(text)

Names are Docker's: `alpine` is docker.io/library/alpine:latest, `user/tool:1` is docker.io/user/tool:1, a first part
with a dot or a colon is another registry. An image's id is the digest its name stood for at the registry (the list of
builds for a multi-processor image, else its manifest): the id a current Docker gives the same pull (seen on server-1:
alpine:3.20 = sha256:d9e853e87e55...), so what is keyed by it (the folder members cache an image under) stays the same.

Kept under <root>: blobs/sha256/<hex> (configs and layers as the registry serves them) and images.json (name -> its
manifest). As a command it answers the few `docker` words the store uses, with the same output:

    registry.py pull <image> | images [--format ...] | rmi <image> | search [--limit n] [--format '{{json .}}'] <text> | load -i <tar>

Python 3.10+ stdlib only (zstd-compressed layers need Python 3.14 or the `zstd` program)."""
import errno, fcntl, hashlib, http.client, io, json, lzma, os, platform, re, shutil, subprocess, sys, tarfile, tempfile, threading, time, urllib.error, urllib.parse, urllib.request, zlib
import durable                  # its renames reach the disk whole, also run on its own (LF-12)

DEFAULT_ROOT = os.environ.get("TWINAX_OCI_ROOT", "/var/lib/twinax/data/engine/oci")   # core.DATA + /engine/oci
HUB, HUB_HOST = "docker.io", "registry-1.docker.io"
SEARCH = "https://index.docker.io/v1/search"                # what `docker search` itself asks
INDEX_TYPES = ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json")
MANIFEST_TYPES = ("application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")
ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64", "armv7l": "arm", "armv6l": "arm", "i386": "386",
        "i686": "386", "ppc64le": "ppc64le", "s390x": "s390x", "riscv64": "riscv64", "loongarch64": "loong64", "mips64": "mips64le"}
VARIANT = {"armv7l": "v7", "armv6l": "v6"}
NAME_OK = re.compile(r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*")
TAG_OK = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
DIGEST_OK = re.compile(r"sha256:[0-9a-f]{64}")
TIMEOUT_S = 60
CHUNK = 1 << 20
ROOM_KEEP = 1 << 30                 # a pull leaves this much of the disk free
WH, OPAQUE = ".wh.", ".wh..wh..opq"
# what a container engine gives every new container's files: its mount points where the image has none, and the files and
# the link it sets up itself, always its own (ENGINE_OWN: an image's own /etc/hosts or /etc/mtab is not in an engine's
# export). An export through an engine carries them, so this one does too. Checked against Docker's own export of the
# same image, 2026-12-05, every entry's name, type, mode, owner, size, link and content: alpine:3.20 (server-1, 522
# entries), nginx:1.27-alpine (8 layers, 2213) and quay.io/frrouting/frr:10.2.1 (7 layers, 2612): no difference.
ADDED = (("dir", "dev"), ("dir", "dev/pts"), ("dir", "dev/shm"), ("dir", "proc"), ("dir", "sys"), ("file", ".dockerenv"),
         ("dir", "etc"), ("file", "etc/resolv.conf"), ("file", "etc/hosts"), ("file", "etc/hostname"), ("file", "dev/console"),
         ("link", "etc/mtab"))
ENGINE_OWN = frozenset(name for kind, name in ADDED if kind != "dir")


class RegistryError(Exception):
    """The image cannot be had; the message is one sentence for the user."""


def parse(image):
    """'alpine:3.20' -> {"host", "repo", "ref", "name"}: the registry to ask, the repository there, the tag or digest, and
    the name the image is listed under (Docker's short form for Docker Hub)."""
    text = str(image or "").strip()
    digest = None
    if "@" in text:
        text, digest = text.split("@", 1)
        if not DIGEST_OK.fullmatch(digest):
            raise RegistryError(f"not an image name: {image!r}")
    first, _, rest = text.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        host, path = first, rest
    else:
        host, path = HUB, text
    repo, tag = path, "latest"
    if ":" in path.rsplit("/", 1)[-1]:
        repo, tag = path.rsplit(":", 1)
    if not NAME_OK.fullmatch(repo) or not TAG_OK.fullmatch(tag) or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(:\d+)?", host):
        raise RegistryError(f"not an image name: {image!r}")
    if host == HUB and "/" not in repo:
        full, short = "library/" + repo, repo
    elif host == HUB and repo.startswith("library/") and repo.count("/") == 1:
        full, short = repo, repo[len("library/"):]         # Docker's own images, written out in full: listed by their short name
    else:
        full, short = repo, repo if host == HUB else f"{host}/{repo}"
    return {"host": HUB_HOST if host == HUB else host, "repo": full, "ref": digest or tag,
            "name": f"{short}@{digest}" if digest else f"{short}:{tag}", "shown": f"{host}/{full}:{tag}"}


def platform_of(machine=None):
    m = machine or platform.machine()
    return {"os": "linux", "architecture": ARCH.get(m, m), **({"variant": VARIANT[m]} if m in VARIANT else {})}


def _http(url, headers=None, auth=None, method="GET"):
    """One request -> (status, headers, body file). The Authorization header is never sent on to another host: registries
    answer a layer with a redirect to their storage, which refuses a request that carries someone else's token."""
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    if auth:
        req.add_unredirected_header("Authorization", auth)
    try:
        r = urllib.request.urlopen(req, timeout=TIMEOUT_S)
        return r.status, r.headers, r
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RegistryError(f"the registry did not answer ({getattr(e, 'reason', e)}): is this server on the internet?")


def _loopback(host):
    """A registry on this machine only: "localhost" or a loopback address, with an optional port (never a name that only
    starts with "localhost", like localhost.example.com)."""
    import ipaddress
    if host.startswith("["):                                 # [IPv6]:port
        h = host[1:host.find("]")] if "]" in host else host
    else:
        h = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    if h.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


# ---------------------------------------------------------------- sign-ins to registries (audit 12-13, BD3-05: only
# anonymous pulls; the old platform's Docker pulled with its own logins). Kept beside the images, root only, never sent back.
HOST_OK = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(:\d+)?")


def login_host(host):
    """The host a sign-in is kept under: Docker Hub by any of its names is the host its pulls ask."""
    h = str(host or "").strip().lower()
    return HUB_HOST if h in (HUB, "index.docker.io", HUB_HOST, "hub.docker.com") else h


LOGINS = os.environ.get("TWINAX_REGISTRY_LOGINS", os.path.join(os.path.dirname(DEFAULT_ROOT), "registry-logins.json"))   # one file for
# every image store of this server (the CLI's and the container builder's)


def logins(path=None):
    """{host: {"user", "password"}}; {} when none are kept."""
    try:
        with open(path or LOGINS) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return {h: v for h, v in d.items() if isinstance(v, dict) and v.get("user") and v.get("password")} if isinstance(d, dict) else {}


def logins_shown(path=None):
    """[{host, user}]: what a page may show (never a password or token)."""
    return [{"host": h, "user": v["user"]} for h, v in sorted(logins(path).items())]


def set_login(host, user, password, path=None):
    """Keep (or replace) the sign-in for `host`; None as the password forgets it. Raises RegistryError with the sentence."""
    h = login_host(host)
    if not HOST_OK.fullmatch(h):
        raise RegistryError("the registry is its host name, like ghcr.io or registry.example.com:5000")
    with _logins_lock:                  # two admins saving at once: each read-and-write whole, none lost
        return _set_login(h, user, password, path)


_logins_lock = threading.Lock()


def _set_login(h, user, password, path):
    d = logins(path)
    if password is None:
        d.pop(h, None)
    else:
        user, password = str(user or "").strip(), str(password)
        if not user or len(user) > 200 or any(c in user for c in ":\r\n"):
            raise RegistryError("the user name is one line of at most 200 characters, without a colon")
        if not password or len(password) > 4096 or any(c in password for c in "\r\n"):
            raise RegistryError("the password or token is one line of at most 4096 characters")
        d[h] = {"user": user, "password": password}
    path = path or LOGINS
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.replace(tmp, path)
    return h


class Client:
    """One registry, one repository: its token (asked for when the registry says where), manifests and blobs. `login`:
    {"user", "password"} kept for this registry, or None (anonymous)."""
    def __init__(self, host, repo, http=_http, login=None):
        self.host, self.repo, self.http, self.auth, self.login = host, repo, http, None, login
        self.base = f"{'http' if _loopback(host) else 'https'}://{host}/v2/{repo}"

    def _basic(self):
        import base64
        return "Basic " + base64.b64encode(f"{self.login['user']}:{self.login['password']}".encode()).decode()

    def _token(self, challenge):
        """A `WWW-Authenticate: Bearer realm=...,service=...,scope=...` answer -> the token its realm gives (with the kept
        sign-in when there is one); `Basic` -> the kept sign-in itself."""
        kind, _, rest = (challenge or "").partition(" ")
        if kind.lower() == "basic" and self.login:
            if not self.base.startswith("https://") and not _loopback(self.host):
                raise RegistryError(f"{self.host}: a password is sent over https only")
            return self._basic()
        if kind.lower() != "bearer":
            raise RegistryError(f"{self.host} wants a sign-in twinax lab does not have for it: add it in Images > Add > "
                                "Registry sign-in" if not self.login else f"{self.host} refused the kept sign-in")
        p = dict(re.findall(r'(\w+)="([^"]*)"', rest))
        if not p.get("realm"):
            raise RegistryError(f"{self.host} did not say where its access token is given")
        scheme = urllib.parse.urlsplit(p["realm"]).scheme.lower()
        if scheme != "https" and not (scheme == "http" and self.base.startswith("http://")):    # http only for a registry on
            raise RegistryError(f"{self.host} gives its access token at {p['realm'][:100]}: only an https address is asked")   # this machine
        q = {k: v for k, v in (("service", p.get("service")), ("scope", p.get("scope") or f"repository:{self.repo}:pull")) if v}
        st, _, body = self.http(p["realm"] + ("&" if "?" in p["realm"] else "?") + urllib.parse.urlencode(q),
                                None, self._basic() if self.login else None)
        try:
            d = json.loads(body.read()) if st == 200 else {}
        except ValueError:
            d = {}
        finally:
            body.close()
        tok = d.get("token") or d.get("access_token")
        if not tok:
            if self.login and st in (401, 403):
                raise RegistryError(f"{self.host} refused the kept sign-in of {self.login['user']} ({st}): check it in Images")
            raise RegistryError(f"{self.host} gave no access token ({st}): the image may be private, or its name wrong")
        return "Bearer " + tok

    def get(self, path, accept=None, extra=None):
        headers = {**({"Accept": ", ".join(accept)} if accept else {}), **(extra or {})}
        st, hd, body = self.http(self.base + path, headers, self.auth)
        if st == 401:                                   # the registry says where a token is given: asked once, then again
            body.close()
            self.auth = self._token(hd.get("WWW-Authenticate"))
            st, hd, body = self.http(self.base + path, headers, self.auth)
        return st, hd, body

    def why(self, st, what):
        if st in (401, 403, 404):
            return f"{what} is not there (or is private): check the name and the tag"
        if st == 429:
            return "the registry says this address has pulled too many images for now: try again later"
        return f"the registry answered {st} for {what}"


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm(name):
    """A member's path inside the image: no leading ./ or /, no trailing /; "" for the root itself; None when it would
    leave the image (a `..` part)."""
    parts = [p for p in str(name).split("/") if p not in ("", ".")]
    return None if ".." in parts else "/".join(parts)


def _zstd(path):
    with open(path, "rb") as f:
        return f.read(4) == b"\x28\xb5\x2f\xfd"


def open_layer(path):
    """(tar file read as a stream, close()) of one layer blob: plain, gzip, bzip2, xz, or zstd."""
    if _zstd(path) and sys.version_info < (3, 14):
        exe = shutil.which("zstd")
        if not exe:
            raise RegistryError("a layer of this image is zstd-compressed and this server has no `zstd` program to read it")
        p = subprocess.Popen([exe, "-dc", path], stdout=subprocess.PIPE)
        t = tarfile.open(fileobj=p.stdout, mode="r|")
        return t, lambda: (t.close(), p.stdout.close(), p.wait())
    t = tarfile.open(path, "r|*")
    return t, t.close


class Store:
    def __init__(self, root=None, http=_http, machine=None):
        self.root, self.http, self.machine = root or DEFAULT_ROOT, http, machine
        self.logins_path = LOGINS
        self.index = os.path.join(self.root, "images.json")

    # ---- the table of names
    def _blob(self, digest):
        if not DIGEST_OK.fullmatch(str(digest)):
            raise RegistryError(f"not a sha256 digest: {str(digest)[:80]!r}")
        return os.path.join(self.root, "blobs", "sha256", digest.split(":")[1])

    def _lock_of(self, digest):
        return os.path.join(self.root, "locks", os.path.basename(self._blob(digest)))

    def _read(self):
        try:
            with open(self.index) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _read_strict(self):
        """The table for a change: {} only when there is none yet. A table that is there and cannot be read stops the
        change: read as empty, a pull wrote a table of one image over every other name (Codex part 3, D17)."""
        try:
            with open(self.index) as f:
                d = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise RegistryError(f"the image store's table cannot be read ({e}): nothing was changed")
        if not isinstance(d, dict):
            raise RegistryError("the image store's table is not one: nothing was changed")
        return d

    def _change(self, fn, after=None):
        """One change of the table, by one process at a time, written whole (the old file or the new one, never half).
        `after(out)` runs once the new table is written, still under the lock (what a removal deletes from the disk)."""
        os.makedirs(self.root, exist_ok=True)
        with open(os.path.join(self.root, ".lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            table = self._read_strict()
            out = fn(table)
            tmp = f"{self.index}.{os.getpid()}.part"
            with open(tmp, "w") as f:
                json.dump(table, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.index)
            if after is not None:
                after(out)
            return out

    def _whole(self, entry, name):
        """Under the table's lock, before a name is published: every file of its image is here. A removal of another name
        that shared a layer could delete it between the pull's check and its publication, and the name then pointed at a
        missing layer (Codex part 3, D21). The name is not published; pulling again fetches what went."""
        for d in [entry.get("config")] + [l.get("digest") for l in entry.get("layers") or []]:    # (a manifest is not kept as a file)
            if d and not os.path.isfile(self._blob(d)):
                raise RegistryError(f"a file of {name} was removed while it was being got: get it again")

    def stamp(self):
        """What changes whenever a name is pulled, loaded or removed (None: nothing was ever kept here)."""
        try:
            st = os.stat(self.index)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    def _entry(self, image):
        try:
            return self._read().get(parse(image)["name"])
        except RegistryError:
            return None

    def images(self):
        return sorted(self._read())

    def inspect(self, image):
        """The image as an engine describes it (`Id` = the digest its name stood for, `Config` = what it runs), or None."""
        e = self._entry(image)
        if not e:
            return None
        try:
            with open(self._blob(e["config"])) as f:
                cfg = json.load(f)
        except (OSError, ValueError, KeyError, RegistryError):
            return None
        return {"Id": e.get("id") or e["config"], "RepoTags": [parse(image)["name"]], "Config": cfg.get("config") or {},
                "Architecture": cfg.get("architecture"), "Os": cfg.get("os"), "Size": sum(int(l.get("size") or 0) for l in e.get("layers") or [])}

    def remove(self, image, keep=()):
        """Forget the name; a blob no other name uses goes with it. `keep`: the names the labs use, which stay whatever they
        are. -> False when the name was not kept."""
        name, keep = parse(image)["name"], {parse(k)["name"] for k in keep}
        gone = []

        def drop(table):
            if name not in table:
                return False
            gone.append(table.pop(name))
            left = [n for n, e in table.items() if e.get("id") == gone[0].get("id")]
            if all("@sha256:" in n and n not in keep for n in left):       # its other names are digests, which no list shows: nobody could
                gone.extend(table.pop(n) for n in left)  # delete them, and they held every layer (final audit B-27)
            return True
        return self._change(drop, after=lambda _: self._delete_unused(gone))

    def _delete_unused(self, gone):
        """The files only these entries used. Only once the table without them is written: before, a table that failed to be
        written left a name pointing at files already gone (Codex part 3, D21). Under the same lock as every pull's publication."""
        files = lambda e: {e.get("config"), e.get("manifest"), *(l.get("digest") for l in e.get("layers") or [])}
        used = set().union(*map(files, self._read_strict().values()))
        for d in set().union(*map(files, gone)) - used - {None}:
            for p in (self._blob, self._lock_of):
                try:
                    os.remove(p(d))
                except (OSError, RegistryError):
                    pass

    # ---- pull
    def _fetch(self, client, digest, size, what):
        """One blob into the store, checked against its digest. Already there (and whole) = nothing asked. A copy cut short
        stays as <blob>.part and is continued from where it stopped when the registry allows it."""
        path = self._blob(digest)
        whole = lambda: os.path.isfile(path) and (not size or os.path.getsize(path) == int(size))
        if whole():
            return False
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # one pull of a blob at a time: two images sharing a layer wrote one .part at once (audit 12-13, BD3-01). Its lock
        # file lives beside the blobs, never among them, and goes with the blob (delete in remove)
        os.makedirs(os.path.join(self.root, "locks"), exist_ok=True)
        with open(self._lock_of(digest), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return False if whole() else self._fetch_part(client, digest, path, what, int(size or 0))

    def _fetch_part(self, client, digest, path, what, size=0):
        part = path + ".part"
        for again in (True, False):
            h, have = hashlib.sha256(), os.path.getsize(part) if os.path.isfile(part) else 0
            st, hd, body = client.get(f"/blobs/{digest}", extra={"Range": f"bytes={have}-"} if have else None)
            try:
                if st == 416 and have and again:         # nothing left to continue (the copy was whole, or is not this blob's)
                    os.remove(part)
                    continue
                if st == 206 and have:
                    with open(part, "rb") as f:
                        for chunk in iter(lambda: f.read(CHUNK), b""):
                            h.update(chunk)
                elif st == 200:
                    have = 0
                else:
                    raise RegistryError(client.why(st, what))
                with open(part, "ab" if have else "wb") as f:
                    for chunk in iter(lambda: body.read(CHUNK), b""):
                        h.update(chunk)
                        f.write(chunk)
                    f.flush()
                    os.fsync(f.fileno())
                # closed before its end, politely: a cut download, not a damaged one. It was thrown away and began again
                # from nothing at every try (Duet B-507)
                got, length = os.path.getsize(part), str(hd.get("Content-Length") or "")
                if got < (size or (have + int(length) if length.isdigit() else 0)):
                    raise OSError("the connection was closed before its end")
            except (OSError, urllib.error.URLError, http.client.HTTPException) as e:
                raise RegistryError(f"the download of {what} stopped ({e}): start it again, it goes on from where it was")
            finally:
                body.close()
            break
        if "sha256:" + h.hexdigest() != digest:
            os.remove(part)                              # never kept: the next try starts it afresh
            raise RegistryError(f"{what} did not arrive whole (its checksum is wrong): start the download again")
        os.replace(part, path)
        return True

    def _manifest(self, client, ref, name):
        """The image manifest for this machine's processor -> (the digest the name stood for, its own digest, the manifest).
        A list of builds (multi-arch) is read first and this machine's build chosen from it; every answer is checked
        against the digest it was asked by."""
        want, top = platform_of(self.machine), None
        for _ in range(3):                               # a list may name a list once; never a loop
            st, hd, body = client.get(f"/manifests/{ref}", accept=INDEX_TYPES + MANIFEST_TYPES)
            try:
                raw = body.read() if st == 200 else b""
            except (OSError, http.client.HTTPException) as e:
                raise RegistryError(f"the description of image {name} did not arrive whole ({e}): try again")
            finally:
                body.close()
            if st != 200:
                raise RegistryError(client.why(st, f"image {name}"))
            digest = "sha256:" + hashlib.sha256(raw).hexdigest()
            said = ref if DIGEST_OK.fullmatch(str(ref)) else (hd.get("Docker-Content-Digest") or digest)
            if said != digest:
                raise RegistryError(f"the description of image {name} did not arrive whole (its checksum is wrong): try again")
            top = top or digest
            try:
                m = json.loads(raw)
            except ValueError:
                raise RegistryError(f"the registry's description of image {name} cannot be read")
            kind = m.get("mediaType") or hd.get("Content-Type") or ""
            if kind in INDEX_TYPES or "manifests" in m:
                rows = [r for r in m.get("manifests") or [] if isinstance(r.get("platform"), dict)]
                fit = [r for r in rows if r["platform"].get("os") == want["os"] and r["platform"].get("architecture") == want["architecture"]]
                best = [r for r in fit if r["platform"].get("variant") == want.get("variant")] or \
                       [r for r in fit if not want.get("variant") or want["architecture"] != "arm"] or \
                       ([] if want.get("variant") != "v7" else [r for r in fit if r["platform"].get("variant") == "v6"])
                if not best:
                    have = sorted({f"{r['platform'].get('os')}/{r['platform'].get('architecture')}" for r in rows if r["platform"].get("os") != "unknown"})
                    raise RegistryError(f"image {name} has no build for this server's processor ({want['architecture']}); it has: {', '.join(have) or 'none'}")
                ref = best[0]["digest"]
                continue
            if m.get("schemaVersion") != 2 or not isinstance(m.get("config"), dict) or not isinstance(m.get("layers"), list):
                raise RegistryError(f"image {name} is in a format too old to use (made before 2017): use a newer tag of it")
            return top, digest, m
        raise RegistryError(f"the registry's description of image {name} leads nowhere")

    def pull(self, image, say=None):
        """Fetch `image` for this machine. -> {"name", "id", "digest", "new"}. `say(line)` hears each step, as `docker pull` prints it."""
        say = say or (lambda line: None)
        p = parse(image)
        client = Client(p["host"], p["repo"], self.http, login=logins(self.logins_path).get(p["host"]))
        say(f"{p['ref']}: Pulling from {p['repo']}")
        top, digest, m = self._manifest(client, p["ref"], p["name"])
        size = lambda b: int(b.get("size") or 0) if isinstance(b, dict) and str(b.get("size") or 0).isdigit() else 0
        left = sum(size(l) for l in m["layers"] if DIGEST_OK.fullmatch(str(isinstance(l, dict) and l.get("digest"))) and not os.path.isfile(self._blob(l["digest"])))
        os.makedirs(self.root, exist_ok=True)
        room = shutil.disk_usage(self.root).free
        if left and room < left + ROOM_KEEP:         # asked before the first byte: it filled the disk to the last one (final audit B-16)
            raise RegistryError(f"not enough free disk for {p['name']}: it needs {(left + ROOM_KEEP) >> 20} MB free (1 GB of it stays free), "
                                f"{room >> 20} MB is free")
        # its description first: an image made for another processor is refused before its layers are fetched
        new = self._fetch(client, m["config"]["digest"], m["config"].get("size"), f"the description of {p['name']}")
        self._runs_here(m["config"]["digest"], p["name"])
        for l in m["layers"]:
            if l.get("mediaType", "").endswith(("foreign.diff.tar.gzip", "nondistributable.v1.tar+gzip", "nondistributable.v1.tar")):
                raise RegistryError(f"image {p['name']} has a layer its registry does not hand out (a Windows base image): it cannot run here")
            if not DIGEST_OK.fullmatch(str(l.get("digest"))):
                raise RegistryError(f"the registry's description of image {p['name']} cannot be read")
            short = l["digest"].split(":")[1][:12]
            if self._fetch(client, l["digest"], l.get("size"), f"a layer of {p['name']}"):
                new = True
                say(f"{short}: Pull complete")
            else:
                say(f"{short}: Already exists")
        entry = {"id": top, "manifest": digest, "config": m["config"]["digest"], "pulled": int(time.time()),
                 "layers": [{"digest": l["digest"], "size": l.get("size"), "mediaType": l.get("mediaType")} for l in m["layers"]]}

        old = []

        def put(table):
            self._whole(entry, p["name"])
            was = table.get(p["name"])
            table[p["name"]] = entry
            old.extend([was] if was else [])
            return not was or was.get("id") != entry["id"]
        changed = self._change(put, after=lambda _: self._delete_unused(old))      # the older version's own layers (B-27)
        say(f"Digest: {top}")
        say(f"Status: {'Downloaded newer image' if changed or new else 'Image is up to date'} for {p['name']}")
        say(p["shown"])
        return {"name": p["name"], "id": top, "digest": digest, "new": bool(changed or new)}

    def _runs_here(self, config, name):
        """Refuse an image made for another system or processor: it was listed, and its device ended at every start (final
        audit, Duet B-509, B-612). An image that names none is taken, as every engine does."""
        with open(self._blob(config)) as f:
            cfg = json.load(f)
        if cfg.get("os") not in (None, "", "linux"):
            raise RegistryError(f"image {name} is a {cfg.get('os')} image: only Linux images run here")
        want, have = platform_of(self.machine)["architecture"], cfg.get("architecture")
        if have and have != want and (have, want) != ("386", "amd64"):        # (an x86-64 machine runs 32-bit programs)
            raise RegistryError(f"image {name} is made for {have} processors, and this server's is {want}: get the {want} build of it")

    def tag(self, image, name):
        """List the image `image` names under `name` too (a pull by digest, then its readable name: `docker tag`)."""
        src, dst = parse(image)["name"], parse(name)["name"]

        def put(table):
            if src not in table:
                raise RegistryError(f"there is no image {src} to name {dst}")
            self._whole(table[src], dst)
            table[dst] = dict(table[src])
        self._change(put)

    # ---- load: an image saved to a file (`docker save`, or an OCI layout archive)
    def load(self, tar_path, say=None):
        """Take the images of a saved archive into the store. -> the names loaded."""
        say = say or (lambda line: None)
        os.makedirs(self.root, exist_ok=True)
        for n in os.listdir(self.root):                    # what a load that was cut unpacked
            if n.startswith(".load-") and not os.path.exists("/proc/" + n[6:].split("-")[0]):
                shutil.rmtree(os.path.join(self.root, n), ignore_errors=True)
        tmp = tempfile.mkdtemp(prefix=f".load-{os.getpid()}-", dir=self.root)        # one each: two builds at once are two threads of one process
        alias, kept, brought = {}, {}, set()               # a layer named by a link to another's file; file -> (digest, size)

        def keep(rel):
            rel = _norm(rel)
            for _ in range(8):
                rel = alias.get(rel, rel)
            if rel not in kept:
                src = os.path.join(tmp, rel or "-")
                d = "sha256:" + _sha(src)
                dst = self._blob(d)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if os.path.exists(dst):
                    os.remove(src)
                else:
                    brought.add(d)                         # before the move: a load cut right after it takes it back too
                    os.replace(src, dst)
                kept[rel] = (d, os.path.getsize(dst))
            return kept[rel]
        try:
            with tarfile.open(tar_path) as t:
                for m in t:
                    name = _norm(m.name)
                    if not name:
                        continue
                    if m.issym() and not m.linkname.startswith("/"):
                        alias[name] = _norm(os.path.normpath(os.path.join(os.path.dirname(name), m.linkname)))
                    if not (m.isreg() or m.isdir()):
                        continue                           # nothing is ever written outside this folder
                    dest = os.path.join(tmp, name)
                    if m.isdir():
                        os.makedirs(dest, exist_ok=True)
                        continue
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with t.extractfile(m) as src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out, CHUNK)
            with open(os.path.join(tmp, "manifest.json")) as f:
                rows = json.load(f)
            names = []
            for row in rows if isinstance(rows, list) else []:
                layers = [dict(zip(("digest", "size"), keep(rel))) for rel in row.get("Layers") or []]
                entry = {"manifest": None, "config": keep(row["Config"])[0], "layers": layers, "pulled": int(time.time())}
                self._runs_here(entry["config"], (row.get("RepoTags") or ["this file's image"])[0])
                for tag in row.get("RepoTags") or []:
                    name = parse(tag)["name"]
                    self._change(lambda table, name=name, entry=entry: (self._whole(entry, name), table.__setitem__(name, entry)))
                    names.append(name)
                    say(f"Loaded image: {name}")
        except (OSError, EOFError, zlib.error, lzma.LZMAError, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError) as e:
            if isinstance(e, OSError) and e.errno == errno.ENOSPC:
                raise RegistryError("the disk is full: free some space, then add the file again")
            raise RegistryError(f"this file is not a saved container image, or it is damaged ({type(e).__name__}: {e})")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            if brought:                                    # what no name took: gigabytes nobody listed (final audit, Duet B-508)
                self._change(lambda table: None, after=lambda _: self._delete_unused([{"layers": [{"digest": d} for d in brought]}]))
        if not names:
            raise RegistryError("this file holds no named image: save it with its name (docker save name:tag)")
        return names

    # ---- export: the layers as one archive
    def export(self, image, out_path):
        """The image's files as one tar at `out_path`, as an engine's export of a new container of it: every layer applied
        in order (a later layer's file replaces an earlier one's, its whiteouts delete), plus what an engine adds to every
        new container (ADDED). -> the archive's size."""
        e = self._entry(image)
        if not e:
            raise RegistryError(f"image {image} is not on this server")
        layers = [self._blob(l["digest"]) for l in e.get("layers") or []]
        for p in layers:
            if not os.path.isfile(p):
                raise RegistryError(f"image {image} is not whole on this server: download it again")
        try:
            with tarfile.open(out_path, "w", format=tarfile.PAX_FORMAT) as out:
                seen = flatten(layers, out, drop=ENGINE_OWN)
                add_engine_files(out, seen)
        except (OSError, tarfile.TarError, EOFError) as err:
            try:
                os.remove(out_path)
            except OSError:
                pass
            raise RegistryError(f"the files of image {image} could not be put together: {err}")
        return os.path.getsize(out_path)


def _hidden(path, cut, opq):
    """Is `path` deleted by a layer above: itself or a folder above it whited out or replaced by a file (`cut`), or a
    folder above it made opaque (`opq`)?"""
    if path in cut or "" in opq:                           # "" = the image's own top folder was emptied
        return True
    parts = path.split("/")
    return any(a in cut or a in opq for a in ("/".join(parts[:i]) for i in range(1, len(parts))))


def _clean(m, name):
    """The member under its path in the image, with only the extended headers that are about the file itself (its
    extended attributes): a kept `path` header would win over the name it is written under."""
    m.name = name
    m.pax_headers = {k: v for k, v in (m.pax_headers or {}).items() if k.startswith(("SCHILY.xattr.", "LIBARCHIVE.xattr."))}
    return m


def flatten(layers, out, drop=()):
    """Write the files of `layers` (bottom first) into the tar `out`, as they are once every layer is applied.
    Read from the top layer down, so each file is written once, from the layer that has the last word on it:
    a path a higher layer wrote, deleted (`.wh.<name>`), emptied (`.wh..wh..opq` in its folder) or turned into a file is
    skipped in the layers below. A hard link whose target was replaced above becomes a file of its own with the
    target's bytes from its own layer (the two were one file there); one whose target is in a lower layer is written
    after that layer. `drop` = paths never written from any layer. -> {path: is a folder} of everything written."""
    seen, cut, opq, late = {}, set(), set(), []
    for path in reversed(layers):
        here, cut_here, opq_here, lost = {}, set(), set(), []     # this layer's own: they hide only what is below it
        t, close = open_layer(path)
        try:
            for m in t:
                name = _norm(m.name)
                if not name:                               # the root itself, or a path that would leave the image
                    continue
                folder, _, base = name.rpartition("/")
                if base == OPAQUE:
                    opq_here.add(folder)
                    continue
                if base.startswith(WH):
                    cut_here.add(f"{folder}/{base[len(WH):]}" if folder else base[len(WH):])
                    continue
                if name in seen or name in drop or _hidden(name, cut, opq):
                    if name in seen and not m.isdir():     # not written (a higher layer has the path), but here it was a file:
                        cut_here.add(name)                 # whatever lower layers have under it ended with this layer
                    continue
                if m.islnk():
                    target = _norm(m.linkname)
                    target = next((t0 for n0, t0, _ in lost if n0 == target), target)     # a link to a link that is itself waiting
                    if target and target in here and not here[target] and all(n0 != target for n0, _, _ in lost):
                        m.linkname = target
                        out.addfile(_clean(m, name))
                    elif target:
                        lost.append((name, target, m))     # its target is not this layer's to give, or was replaced above
                    here[name] = False
                    continue
                if not (m.isreg() or m.isdir() or m.issym() or m.ischr() or m.isblk() or m.isfifo()):
                    continue
                if m.isreg():
                    out.addfile(_clean(m, name), t.extractfile(m))
                else:
                    out.addfile(_clean(m, name))
                here[name] = m.isdir()
        finally:
            close()
        if lost:
            late += _relink(path, lost, out, here)
        seen.update(here)
        cut |= cut_here | {n for n, is_dir in here.items() if not is_dir}
        opq |= opq_here
    for name, target, m in late:                           # links to a lower layer's file: written now that it is in
        if target in seen and not seen[target]:
            m.linkname = target
            out.addfile(_clean(m, name))
        else:
            seen.pop(name, None)
    return seen


def _relink(path, lost, out, here):
    """Hard links of one layer whose target this pass did not write from that layer. The target is in the layer but was
    replaced by a higher one: the link gets the target's own bytes, as a file. Not in the layer at all: kept for later."""
    want, late = {}, []
    for name, target, m in lost:
        want.setdefault(target, []).append((name, m))
    t, close = open_layer(path)
    try:
        for m in t:
            n = _norm(m.name)
            if n in want and m.isreg():
                data = t.extractfile(m).read()             # a file with hard links to it: binaries and their aliases, small
                for name, link in want.pop(n):
                    link.type, link.linkname, link.size = tarfile.REGTYPE, "", len(data)
                    out.addfile(_clean(link, name), io.BytesIO(data))
    finally:
        close()
    for target, rows in want.items():
        late += [(name, target, m) for name, m in rows]
    return late


def add_engine_files(out, seen, now=None):
    """The mount points and empty files an engine gives every new container, where the image has none of that name."""
    now = int(time.time()) if now is None else now
    for kind, name in ADDED:
        if name in seen:
            continue
        m = tarfile.TarInfo(name)
        m.mtime, m.mode, m.uid, m.gid = now, 0o755, 0, 0
        if kind == "dir":
            m.type = tarfile.DIRTYPE
        elif kind == "link":
            m.type, m.linkname, m.mode = tarfile.SYMTYPE, "/proc/mounts", 0o777
        out.addfile(m)
        seen[name] = kind == "dir"


def search(text, limit=24, http=_http):
    """Docker Hub's own search, as `docker search`: [{"name", "description", "stars", "official"}]."""
    st, _, body = http(f"{SEARCH}?{urllib.parse.urlencode({'q': text, 'n': int(limit)})}")
    try:
        d = json.loads(body.read()) if st == 200 else None
    except ValueError:
        d = None
    finally:
        body.close()
    if not isinstance(d, dict):
        raise RegistryError(f"Docker Hub did not answer the search ({st})")
    return [{"name": r.get("name"), "description": r.get("description") or "", "stars": int(r.get("star_count") or 0),
             "official": bool(r.get("is_official"))} for r in (d.get("results") or [])[:int(limit)]]


def main(argv, store=None, out=None):
    """The `docker` words the store uses, same output: pull, images, rmi, search, load. -> the exit status."""
    out = out or (lambda line: print(line, flush=True))
    args = list(argv)
    while args[:1] == ["-H"]:                              # an engine's address, as the old command line had: not ours
        args = args[2:]
    store = store or Store()
    try:
        cmd, rest = (args[0], args[1:]) if args else ("", [])
        if cmd == "pull" and len(rest) == 1:
            store.pull(rest[0], out)
        elif cmd == "images":
            fmt = rest[rest.index("--format") + 1] if "--format" in rest else "{{.Repository}}:{{.Tag}}"
            for name in store.images():
                repo, _, tag = name.rpartition(":") if "@" not in name else (name.split("@")[0], "", "<none>")
                out(fmt.replace("{{.Repository}}", repo).replace("{{.Tag}}", tag))
        elif cmd == "rmi" and rest:
            at = rest.index("--keep") if "--keep" in rest else len(rest)      # after it: the names the labs use
            for name in rest[:at]:
                if not store.remove(name, rest[at + 1:]):
                    raise RegistryError(f"No such image: {name}")
                out(f"Untagged: {parse(name)['name']}")
        elif cmd == "search" and rest:
            limit = int(rest[rest.index("--limit") + 1]) if "--limit" in rest else 25
            for r in search(rest[-1], limit, store.http):
                if "--format" in rest:
                    out(json.dumps({"Name": r["name"], "Description": r["description"], "StarCount": str(r["stars"]),
                                    "IsOfficial": "[OK]" if r["official"] else "", "IsAutomated": ""}))
                else:
                    out(f"{r['name']}\t{r['description'][:60]}\t{r['stars']}\t{'[OK]' if r['official'] else ''}")
        elif cmd == "load" and rest[:1] == ["-i"] and len(rest) == 2:
            store.load(rest[1], out)
        else:
            print("usage: registry.py pull <image> | images [--format f] | rmi <image> | search [--limit n] [--format '{{json .}}'] <text> | load -i <tar>",
                  file=sys.stderr)
            return 2
    except RegistryError as e:
        print(f"Error: {e}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

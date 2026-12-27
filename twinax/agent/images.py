"""Image cache of a twinax satellite: base images are copied once from the master, verified, and never booted half-copied.

    cache = Cache(root, Fetcher(agent_dir))
    paths = cache.ensure("qemu", "viosl2-15.2", [{"file": "virtioa.qcow2", "size": 44938752}])   # {file: local path}
    cache.progress()      # {"qemu/viosl2-15.2": {state: copying|ready|failed, done, total, reason}} -> POST /report "images"

Layout: <root>/<kind>/<image>/<file> plus <file>.sha256 (JSON {sha256, size}) written after the check. A download goes to
<file>.part and is renamed only when its size and sha256 (the master's X-Sha256) match; a file without its .sha256, or
with a different size, is not trusted and is fetched again. Python 3.10+ stdlib only.
Design: the cluster spec of 2026-11-21, sections 5.6 and 5.12."""
import contextlib, errno, hashlib, http.client, io, json, logging, os, re, shutil, ssl, threading, time, urllib.parse
import pairing

KINDS = ("qemu", "twinaxqemu", "iol", "ctr", "dynamips", "firmware", "agentpkg")    # firmware, agentpkg: L6g (driver disk, agent update)
ALWAYS_FRESH = ("iourc",)        # the IOL licence: tiny, and a new key of the same length kept the old copy (2026-11-30)
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
RESERVED_SUFFIX = (".part", ".sha256", ".plain", ".unpacked")       # .plain = the launcher's uncompressed copy of an image
# file; .unpacked = ctr.unpack's mark beside a container image's folder
CHUNK = 1 << 20
DISK_MARGIN = 1 << 30                 # keep 1 GB free after the copy
HEADER_WAIT_S, READ_WAIT_S = 900, 60  # the master hashes a big file before its first byte; after that every read must move


class ImageError(Exception):
    """The image is not usable on this machine; the message is shown to the user."""


class NotThere(ImageError):
    """The server has no such image file."""


class Refused(ImageError):
    """The server takes no such question (400): not one of its image files."""


REFUSED = "refused"            # Fetcher.there's word for it


class Cut(ImageError):
    """The copy ended before its last byte: the connection was cut, nothing is wrong with the file."""


ASK_WAIT_S = 10                              # a question about a file (`ask`): a server that is off never holds up a start or the agent's checks
RETRY_FOR_S, RETRY_GAP_S = 300.0, 3.0       # a fetch cut by the server's restart or a blip: asked again this long after its last byte
NO_WAY = (errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EHOSTDOWN, errno.ENETDOWN)


def was_cut(e):
    """Did the connection to the server fail (it restarts, the link blinked)? Never true for this machine's own disk."""
    return isinstance(e, (Cut, ConnectionError, TimeoutError, ssl.SSLError, http.client.HTTPException)) or \
        isinstance(e, OSError) and e.errno in NO_WAY


def patient(fn, got=lambda: 0, clock=time.monotonic, sleep=time.sleep):
    """fn(), asked again while the server does not answer: a restart or an update of the server's service failed every start
    that was fetching from it (final audit, Duet A-508). `got()`: bytes so far; each one that came starts the wait anew."""
    end, had = clock() + RETRY_FOR_S, got()
    while True:
        try:
            return fn()
        except Exception as e:
            if got() != had:
                end, had = clock() + RETRY_FOR_S, got()
            if not was_cut(e) or clock() >= end:
                raise
            logging.getLogger("twinax-agent").info("a fetch from the server was cut (%s): asked again", e)
        sleep(RETRY_GAP_S)


def _free(path):
    while path and not os.path.exists(path):
        path = os.path.dirname(path)
    return shutil.disk_usage(path or "/").free


def _remove(*paths):
    for p in paths:
        try:
            os.remove(p)
        except FileNotFoundError:
            pass


def _nlink(path):
    try:
        return os.stat(path).st_nlink
    except OSError:
        return 0


class Cache:
    def __init__(self, root, fetch, free=_free, chunk=CHUNK, local=False, wait=patient):
        self.wait = wait            # patient(fn, got): a cut fetch is asked again
        # local: this agent runs on the master's own machine, whose files it links (M11): no free space asked before
        self.root, self.fetch, self.free, self.chunk, self.local = root, fetch, free, chunk, local
        self._locks, self._guard, self._progress = {}, threading.Lock(), {}
        self._asked = {}            # (kind, image, file) -> when the server was last asked whether its file is still that one
        self._kept = set()          # local: copies that could not become links (another disk, file gone): not asked again

    # ---- public
    def ensure(self, kind, image, files):
        """Local paths of every file of the image, copying what is missing or untrusted. `files`: [{"file", "size"?}] or names."""
        if kind not in KINDS or not NAME_OK.match(image or ""):
            raise ImageError(f"bad image: {kind}/{image}")
        want = []
        for f in files:
            name, size = (f.get("file"), f.get("size")) if isinstance(f, dict) else (f, None)
            if not NAME_OK.match(name or "") or name.endswith(RESERVED_SUFFIX):
                raise ImageError(f"bad image file name: {name!r}")
            want.append((name, int(size) if size is not None else None))
        key = f"{kind}/{image}"
        d = os.path.join(self.root, kind, image)
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:                                                      # two devices on one image: one copy
            todo = [(n, s) for n, s in want if n in ALWAYS_FRESH or not self._trusted(os.path.join(d, n), s) or self._replaced(kind, image, d, n)]
            if self.local:
                for n, s in want:
                    if (n, s) not in todo and _nlink(os.path.join(d, n)) == 1:
                        self._relink(kind, image, d, n)
            if todo:
                self._set(key, state="copying", done=0, total=sum(s or 0 for _, s in todo), reason="")
                try:
                    for name, size in todo:
                        if name in ALWAYS_FRESH:
                            self._fresh(key, kind, image, d, name)
                        else:
                            self._download(key, kind, image, d, name, size)
                except ImageError as e:
                    self._set(key, state="failed", reason=str(e))
                    raise
                except Exception as e:                                  # network, disk: never an unexplained crash
                    self._set(key, state="failed", reason=f"{type(e).__name__}: {e}")
                    raise ImageError(f"could not copy {key}: {e}")
                self._set(key, state="ready", total=self._progress[key]["done"])
        return {n: os.path.join(d, n) for n, _ in want}

    def progress(self):
        with self._guard:
            return {k: dict(v) for k, v in self._progress.items()}

    def sweep(self):
        """Startup: delete stale *.part files (a copy the agent died in). Returns how many."""
        n = 0
        for dirpath, _, names in os.walk(self.root):
            for f in names:
                if f.endswith(".part"):
                    _remove(os.path.join(dirpath, f))
                    n += 1
        return n

    def drop(self, wanted, mounted, needed):
        """Delete the cached files whose image the server no longer has: "Remove" on the Images page freed nothing, the copy
        (or link) here stayed for good on every machine (final audit, Duet B-602). Kept: what a device of this machine is
        started from (`wanted`: names of images, of image files, of container keys), a mounted folder, and a file `needed()`
        names (a disk here lies on it). -> the paths deleted."""
        out, ask = [], getattr(self.fetch, "there", None)
        if ask is None:
            return out
        for kind in ("qemu", "ctr", "iol", "dynamips"):
            top = os.path.join(self.root, kind)
            for image in sorted(os.listdir(top)) if os.path.isdir(top) else ():
                d = os.path.join(top, image)
                if image in wanted or not NAME_OK.match(image) or (kind, image) == ("iol", "lib") or mounted(d) or not os.path.isdir(d):
                    continue
                files = [f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)) and not f.endswith(RESERVED_SUFFIX)
                         and f not in ALWAYS_FRESH and f not in wanted]
                said = {}
                for f in files:
                    said[f] = ask(kind, image, f)
                    if said[f] is None:                                  # the server does not answer: another time
                        return out
                gone = [f for f in files if said[f] is False]            # (REFUSED: not a file of the server's: kept, Duet V-1)
                if not gone:
                    continue
                with self._guard:
                    lock = self._locks.setdefault(f"{kind}/{image}", threading.Lock())
                with lock:
                    used = needed()                                      # read last: a disk made while the server was asked counts
                    if kind == "ctr" and used is not None and "rootfs.tar" in gone and not any(os.path.join(d, f) in used for f in files):
                        shutil.rmtree(os.path.join(d, "rootfs"), ignore_errors=True)     # before its archive: cut in between, the next pass still sees it
                    for f in gone:
                        path = os.path.join(d, f)
                        if used is None or path in used or path + ".plain" in used:
                            continue
                        _remove(path + ".plain", path + ".sha256", path)
                        out.append(path)
                    if kind == "ctr" and not any(os.path.exists(os.path.join(d, f)) for f in files):
                        shutil.rmtree(d, ignore_errors=True)             # and the folder it was unpacked into
                    elif kind in ("qemu", "ctr"):
                        try:
                            os.rmdir(d)
                        except OSError:
                            pass
        return out

    # ---- internals
    def _set(self, key, **kw):
        with self._guard:
            self._progress.setdefault(key, {"state": "", "done": 0, "total": 0, "reason": ""}).update(kw)

    def _trusted(self, path, size):
        """A final file is trusted only with its .sha256 record and the size recorded there (and the spec's size)."""
        try:
            with open(path + ".sha256") as f:
                rec = json.load(f)
            have = os.stat(path).st_size
            return have == int(rec["size"]) and (size is None or have == size)
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def _replaced(self, kind, image, d, name):
        """Is the server's file another one now, of the same size? (Final audit, Duet A-511: a damaged image put right there
        was never taken by a machine that had it.) Asked at most every 10 s; a server that does not say: no. Its checksum is
        fetched only when its file is not the one of last time."""
        ask, k, now = getattr(self.fetch, "stamp", None), (kind, image, name), time.monotonic()
        if ask is None or now - self._asked.get(k, -1e9) < 10:
            return False
        self._asked[k] = now
        path = os.path.join(d, name)
        stamp = ask(kind, image, name)
        try:
            with open(path + ".sha256") as f:
                rec = json.load(f)
            if not stamp or rec.get("stamp") == stamp:
                return False
            if rec.get("stamp"):
                return self._other(kind, image, name, path, rec, stamp)
        except Exception as e:                          # the server went away meanwhile: the copy here is used, as before
            logging.getLogger("twinax-agent").info("%s/%s: %s not compared with the server's (%s)", kind, image, name, e)
            return False

        def later():
            """A copy of an older agent has no stamp: compared beside the start, which never waits while the server reads the
            whole image for its checksum (Duet V-23). Another file: its record goes, and the next start copies it."""
            try:
                with self._guard:
                    lock = self._locks.setdefault(f"{kind}/{image}", threading.Lock())
                if self._other(kind, image, name, path, rec, stamp, lock):
                    with lock, open(path + ".sha256") as f:
                        if json.load(f) == rec:
                            _remove(path + ".sha256")
            except Exception as e:
                logging.getLogger("twinax-agent").info("%s/%s: %s not compared with the server's (%s)", kind, image, name, e)
            finally:
                self._asked[k] = time.monotonic()
        self._asked[k] = float("inf")                   # one comparison at a time
        threading.Thread(target=later, daemon=True, name="image-compare").start()
        return False

    def _other(self, kind, image, name, path, rec, stamp, lock=None):
        """Is the server's file another one than the copy of record `rec`? The same: its stamp is noted."""
        sha, _, body = self.fetch(kind, image, name)
        body.close()
        if sha != rec["sha256"]:
            logging.getLogger("twinax-agent").warning("%s/%s: %s was replaced on the server: copied again", kind, image, name)
            return True
        with lock or contextlib.nullcontext():
            with open(path + ".sha256") as f:
                if json.load(f) != rec:                 # copied again meanwhile
                    return False
            self._record(path, sha, rec["size"], stamp)
        return False

    def _fresh(self, key, kind, image, d, name):
        """A file fetched at every start (the licence). The spec's size is not asked for (it was the master's at the
        device's first start: a key added since grew the file and every restart of that device failed) and no disk margin
        either (it is bytes); the master's length and sha prove the copy. When the fetch fails (master restarting, a blip),
        the copy already here is used and that is said (Fable review of 2026-11-30, item 1)."""
        path = os.path.join(d, name)
        try:
            self._download(key, kind, image, d, name, None)
        except Exception as e:
            if not os.path.isfile(path):
                raise
            logging.getLogger("twinax-agent").warning("%s/%s: %s not refreshed from the master (%s): the copy here is used",
                                                    kind, image, name, getattr(e, "args", [e])[0] if getattr(e, "args", None) else e)

    def _download(self, key, kind, image, d, name, size):
        path, part = os.path.join(d, name), os.path.join(d, name) + ".part"
        os.makedirs(d, exist_ok=True)
        # whatever was there is not trusted; a file fetched at every start (the licence) stays in place until the new one is
        # swapped in whole: another device's start copies it at that moment (agent 0.7.7: two of four IOL starts of the lab of
        # 12 found it gone, "No such file or directory: .../iourc", 2026-11-30)
        # the launcher's uncompressed copy goes with the image it was made of: a replacement kept the old mtime through a
        # hard link, and the copy, "newer", was used in its place (audit 12-13, A3-02)
        _remove(part, *(() if name in ALWAYS_FRESH else (path, path + ".sha256", path + ".plain")))
        if size is not None and not self.local and self.free(d) < size + DISK_MARGIN:
            raise ImageError(f"not enough disk space for {name}: needs {size >> 20} MB, {self.free(d) >> 20} MB free")
        st = {"sha": None, "h": hashlib.sha256(), "got": 0, "base": self._progress[key]["done"]}
        ask = None if name in ALWAYS_FRESH else getattr(self.fetch, "stamp", None)
        st["stamp"] = ask(kind, image, name) if ask else None            # before the file: one replaced in between is compared later
        once = lambda: self._fetch(key, kind, image, name, size, path, part, st)     # noqa: E731
        try:
            # the licence with a copy here is not waited for: the copy is used (_fresh)
            once() if name in ALWAYS_FRESH and os.path.isfile(path) else self.wait(once, lambda: st["got"])
        except BaseException:
            _remove(part)
            raise

    def _fetch(self, key, kind, image, name, size, path, part, st):
        """One try of _download: it goes on from the bytes a cut try left in `part` (st) while the server's file is the same."""
        sha, total, body = self.fetch(kind, image, name, **({"start": st["got"], "same": st["sha"]} if st["got"] else {}))
        try:
            if st["got"] and (sha != st["sha"] or getattr(body, "start", 0) != st["got"]):
                st.update(h=hashlib.sha256(), got=0)
            st["sha"] = sha
            if size is not None and total != size:
                raise ImageError(f"{name}: the master's copy is {total} bytes but the lab expects {size}")
            if self._link(getattr(body, "local", None), part, total, getattr(body, "local_id", "")):
                body.close()
                os.replace(part, path)
                self._set(key, done=self._progress[key]["done"] + total)
                return self._record(path, sha, total, st["stamp"])
            d = os.path.dirname(path)
            if name not in ALWAYS_FRESH and self.free(d) < total - st["got"] + DISK_MARGIN:
                raise ImageError(f"not enough disk space for {name}: needs {total >> 20} MB, {self.free(d) >> 20} MB free")
            base = st["base"]
            self._set(key, total=max(self._progress[key]["total"], base + total))
            with open(part, "r+b" if st["got"] else "wb") as f:
                f.seek(st["got"])
                f.truncate()                                             # a write cut half-way is not counted in `got`
                while True:
                    chunk = body.read(self.chunk)
                    if not chunk:
                        break
                    f.write(chunk)
                    st["h"].update(chunk)
                    st["got"] += len(chunk)
                    self._set(key, done=base + st["got"])
                f.flush()
                os.fsync(f.fileno())
            if st["got"] != total:
                raise Cut(f"{name}: download incomplete ({st['got']} of {total} bytes)")
            if st["h"].hexdigest() != sha:
                raise ImageError(f"{name}: checksum mismatch, the copy was deleted")
        finally:
            try:
                body.close()
            except Exception:
                pass
        os.replace(part, path)
        self._record(path, sha, total, st["stamp"])

    @staticmethod
    def _record(path, sha, size, stamp=None):
        tmp = path + ".sha256.part"
        with open(tmp, "w") as f:
            json.dump({"sha256": sha, "size": size, **({"stamp": stamp} if stamp else {})}, f)
        os.replace(tmp, path + ".sha256")                               # the record is written last: no record = not trusted

    def _relink(self, kind, image, d, name):
        """M11 on an upgrade: a copy made here before this agent linked the master's own files (a link count of 1) becomes
        a link to the master's file when that file has the same sha and size as the copy's record; otherwise the copy stays
        and is not asked about again (the test master that still held one, 12-09)."""
        path = os.path.join(d, name)
        if path in self._kept:
            return
        self._kept.add(path)
        try:
            with open(path + ".sha256") as f:
                rec = json.load(f)
            sha, total, body = self.fetch(kind, image, name)
        except Exception:
            return
        try:
            if sha == rec.get("sha256") and total == rec.get("size") and self._link(getattr(body, "local", None), path + ".part", total, getattr(body, "local_id", "")):
                os.replace(path + ".part", path)
                self._kept.discard(path)
        except OSError:
            _remove(path + ".part")
        finally:
            try:
                body.close()
            except Exception:
                pass

    @staticmethod
    def _link(local, part, total, local_id=""):
        """The master on this machine named its own file: a hard link to it, no second copy of the image on the same disk
        (audit 12-08, M11). False (then it is copied as from any master) when it cannot be linked: another filesystem, no
        such file, or not the very file the master's checksum is of (a same-size replacement in between was recorded
        under the old digest; final review 12-09, C9). No file id from the master: copied."""
        if not local or not local_id:
            return False
        try:
            os.link(local, part)
        except OSError:
            return False
        st = os.stat(part)
        if f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}" != local_id or st.st_size != total:
            _remove(part)
            return False
        return True


class _Body:
    def __init__(self, resp, conn, local=None, local_id="", start=0):
        self.resp, self.conn, self.local, self.local_id, self.start = resp, conn, local, local_id, start

    def read(self, n=-1):
        return self.resp.read(n)

    def close(self):
        self.conn.close()


class Fetcher:
    """GET /image from the master over the member's mutual-TLS identity. Called as fetch(kind, image, file) ->
    (sha256, size, body) where body has read(n) and close(). `start`, `same`: only what comes after that many bytes, while the
    file is still the one of that sha256; body.start says where it begins (0: the whole file, also from an older server)."""

    def __init__(self, d):
        self.d = d
        self.ctx = ssl.create_default_context(cafile=os.path.join(d, "ca.pem"))
        self.ctx.check_hostname = False                                 # the master is pinned by our private CA instead
        self.ctx.load_cert_chain(os.path.join(d, "cert.pem"), os.path.join(d, "key.pem"))

    def hosts(self):
        """The master's address as it last announced it, then the older ones: read at every fetch, never a startup snapshot
        (an agent started while the master was on another network would otherwise keep asking a dead address)."""
        with open(os.path.join(self.d, "master.json")) as f:
            m = json.load(f)
        return [m["m"]] + [a for a in (m.get("old") or []) if a != m["m"]], int(m["p"])

    def there(self, kind, image, name):
        """Has the server this image file? True, False, REFUSED (it takes no such question), or None: it did not say."""
        try:
            _, _, body = self(kind, image, name, ask=True)
            body.close()
            return True
        except NotThere:
            return False
        except Refused:
            return REFUSED
        except Exception:
            return None

    def stamp(self, kind, image, name):
        """Which file the server has under this name (another value: another file), or None: it did not say."""
        try:
            _, _, body = self(kind, image, name, ask=True)
            try:
                return json.loads(body.read()).get("stamp")
            finally:
                body.close()
        except Exception:
            return None

    def __call__(self, kind, image, name, ask=False, start=0, same=None):
        hosts, port = self.hosts()
        for i, host in enumerate(hosts):
            conn = pairing.MasterHTTPS(host, port, context=self.ctx, timeout=ASK_WAIT_S if ask else HEADER_WAIT_S)   # the master's own certificate (E2-14)
            try:
                conn.request("GET", "/image?" + urllib.parse.urlencode({"kind": kind, "image": image, "file": name, **({"ask": 1} if ask else {})}),
                             headers={"Range": f"bytes={start}-", "If-Range": f'"{same}"'} if start else {})
                break
            except OSError:
                conn.close()
                if i == len(hosts) - 1:
                    raise                                              # no address of the master answers
        try:
            r = conn.getresponse()
            if r.status not in (200, 206):
                try:
                    why = json.loads(r.read() or b"{}").get("error", "")
                except ValueError:
                    why = ""
                raise (NotThere if r.status == 404 and why == "no such image file" else Refused if r.status == 400 else ImageError)(f"the master refused {kind}/{image}/{name}: {r.status} {why}".strip())
            if ask:                                                    # a server before 0.5.11 answers with the whole image: never read
                said = r.read(4096) if r.getheader("Content-Type", "").startswith("application/json") else b"{}"
                return "", 0, _Body(io.BytesIO(said), conn)
            sha, length = (r.getheader("X-Sha256") or "").lower(), r.getheader("Content-Length")
            if not re.fullmatch(r"[0-9a-f]{64}", sha) or not (length or "").isdigit():
                raise ImageError("the master's answer has no checksum or length")
            conn.sock.settimeout(READ_WAIT_S)
            local = urllib.parse.unquote(r.getheader("X-Local-Path") or "") or None
            start = start if r.status == 206 else 0
            return sha, start + int(length), _Body(r, conn, local, r.getheader("X-Local-Id") or "", start)
        except BaseException:
            conn.close()
            raise

"""Getting the image of a shipped light type (engine spec, section 12; plan step 7, Task 4). twinax ships type files and
recipes, never the images: the user's own server gets them.

    start(type_id, t) -> job      pull: twinax's own image store pulls the public image from its registry (no engine);
                                  build: twinax builds twinax's shipped recipe (devtypes/recipes/<recipe>/) with the OCI
                                  runtime (ocibuild.py; no engine: audit 12-08, M6);
                                  download: one dated build, fetched from its publisher and checked against the sha512
                                  in the type file, into a hidden work folder, renamed into place whole at the end;
                                  guide: nothing is fetched, the tile says where the user gets an image they may use
    state(type_id) -> {state: "idle"|"running"|"done"|"failed", step, done, total, reason?}
    installed(t) -> bool          only what is really there and whole counts (nothing half-installed is ever startable)

Members get container images through the master's image serving (ctrimage, step 5b) and QEMU images through the image
cache, as every other image. One job per type at a time; a failed one says why in one sentence and can be started again.
An image that is here is never got again (Already): a base image under live disks is never replaced (review 1, item 1).
A container image is named by its digest where the type gives one, then tagged with its readable name. stdlib only.
"""
import hashlib, http.client, io, json, os, re, shutil, tarfile, tempfile, threading, time, urllib.parse, urllib.request

import imagepaths

HERE = os.path.dirname(os.path.abspath(__file__))
RECIPES = os.path.join(HERE, "devtypes", "recipes")
ENGINE = ("127.0.0.1", 4243)                  # the container engine's own API on this server (as ctrimage)
QEMU_DIR = os.path.join(imagepaths.IMAGES_ROOT, "qemu")     # where a download lands: twinax's own image folder (C5)
LEGACY_QEMU = os.path.join(imagepaths.LEGACY, "qemu")         # an existing EVE-NG image folder, read while it is there (move-in)
IMAGE_OK = re.compile(r"^[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?(@sha256:[0-9a-f]{64})?$")
DIGEST_OK = re.compile(r"^sha256:[0-9a-f]{64}$")
SHA512_OK = re.compile(r"^[0-9a-f]{128}$")
ROOM = 1.1                                    # a download needs this much of its size free, plus the machine's own reserve


class Already(ValueError):
    """The image is here: getting it again could change the base of disks that use it."""
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_jobs, _lock = {}, threading.Lock()


def _engine(method, path, body=None, headers=None, timeout=3600):
    """(status, response) of one engine call; the caller reads and closes the response."""
    c = http.client.HTTPConnection(*ENGINE, timeout=timeout)
    c.request(method, path, body, headers or {})
    return c, c.getresponse()


def _split(image):
    name, _, tag = image.rpartition(":") if ":" in image.split("/")[-1] else (image, "", "latest")
    return name, tag or "latest"


def _qemu_dirs(qemu_dir, legacy):
    """The QEMU folders an image may be in: `qemu_dir` first, an existing EVE-NG folder (move-in) after."""
    return [qemu_dir] + [legacy] if legacy and os.path.isdir(legacy) and os.path.normpath(legacy) != os.path.normpath(qemu_dir) else [qemu_dir]


def own_store():
    """twinax's own image store: the one a container start reads (ctrimage.own_store)."""
    import core, ctrimage
    return ctrimage.own_store(os.path.join(core.DATA, "engine", "ctr"))


def _in_store(g, store):
    """Is the type's image in twinax's own store, by its readable name and, where the type gives one, that very digest?"""
    import registry
    try:
        e = store._read().get(registry.parse(g["image"])["name"])
    except registry.RegistryError:
        return False
    if not e:
        return False
    # one loaded from a saved archive (docker save) names no manifest, so its digest cannot be compared: the person who
    # uploaded it under that name and version said which it is (final audit, agy F-28)
    return not g.get("digest") or not (e.get("id") or e.get("manifest")) or g["digest"] in (e.get("id"), e.get("manifest"))


def installed(t, engine=_engine, qemu_dir=QEMU_DIR, legacy=LEGACY_QEMU, store=None):
    g = (t or {}).get("get") or {}
    how = g.get("how")
    try:
        if how in ("pull", "build") and IMAGE_OK.match(str(g.get("image") or "")):
            try:
                if _in_store(g, store or own_store()):
                    return True
            except Exception:
                pass                                  # no store here: an engine that still holds it counts
            c, r = engine("GET", f"/images/{urllib.parse.quote(g['image'], safe='')}/json", timeout=1)
            try:
                body = r.read()
                if r.status != 200:
                    return False
                if not g.get("digest"):
                    return True
                try:                                  # the readable name must be that very image, not a newer one
                    return any(str(d).endswith("@" + g["digest"]) for d in json.loads(body).get("RepoDigests") or [])
                except (ValueError, AttributeError):
                    return False
            finally:
                c.close()
        if how == "download" and NAME_OK.match(str(g.get("image") or "")) and NAME_OK.match(str(g.get("file") or "")):
            return any(os.path.isfile(os.path.join(d, g["image"], g["file"])) for d in _qemu_dirs(qemu_dir, legacy))
        if how == "guide":
            base = str((t or {}).get("base") or "")
            return bool(base) and any(n.startswith(base + "-") and imagepaths.holds_disks(os.path.join(d, n))   # a disk (G5)
                                      for d in _qemu_dirs(qemu_dir, legacy) if os.path.isdir(d) for n in os.listdir(d))
    except OSError:
        return False
    return False


_seen = {}                    # image -> (time, installed): the palette asks on every opening; the engine is asked once per FRESH_S


FRESH_S = 10.0


def installed_fresh(t, now=time.monotonic):
    """installed(), answered again from the last look for FRESH_S (a job's end clears it, so a finished get shows at once)."""
    key = json.dumps((t or {}).get("get") or {}, sort_keys=True)
    hit = _seen.get(key)
    if hit and now() - hit[0] < FRESH_S:
        return hit[1]
    v = installed(t)
    _seen[key] = (now(), v)
    return v


def state(tid):
    with _lock:
        return dict(_jobs.get(tid) or {"state": "idle"})


def _set(tid, **kw):
    with _lock:
        _jobs.setdefault(tid, {}).update(kw)


def _pull_own(tid, g, store):
    """The type's image pulled by twinax's own store (by its digest where the type gives one), then listed under its
    readable name, which the lab's node carries."""
    name, tag = _split(g["image"])
    say = lambda line: _set(tid, step=str(line)[:120])
    got = store.pull(f"{name}:{tag}@{g['digest']}" if g.get("digest") else g["image"], say=say)
    if got["name"] != g["image"]:
        store.tag(got["name"], g["image"])


def _build_own(tid, g, store, recipes):
    if not NAME_OK.match(str(g.get("recipe") or "")) or not os.path.isfile(os.path.join(recipes, g["recipe"], "Dockerfile")):
        raise RuntimeError(f"twinax lab has no recipe named {g.get('recipe')}")
    import core, ocibuild
    ocibuild.build(os.path.join(recipes, g["recipe"]), g["image"], store, os.path.join(core.DATA, "engine"),
                   say=lambda line: _set(tid, step=str(line)[:120]))


TMP_PREFIX = ".twinax-get-"


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sweep(qemu_dir=QEMU_DIR):
    """What a download cut by a service restart left (.twinax-get-*): removed once, when this module is first loaded after
    the service started, so no job of this process can be writing there. -> the folders removed."""
    gone = []
    try:
        names = os.listdir(qemu_dir)
    except OSError:
        return gone
    for n in names:
        if n.startswith(TMP_PREFIX) and os.path.isdir(os.path.join(qemu_dir, n)):
            shutil.rmtree(os.path.join(qemu_dir, n), ignore_errors=True)
            gone.append(n)
    return gone


def _reserve_bytes():
    """The machine's own reserve (host reserve, agent/reserve.py): what a download must leave free."""
    try:
        import reserve
        return reserve.reserve_mb(reserve.ram_mb()) << 20
    except Exception:
        return 1536 << 20


def _download(tid, g, opener, qemu_dir, free=None, keep=None):
    """Into <qemu_dir>/.twinax-get-<image>/ (a dot folder no image list shows), checked against the type's sha512, then
    the whole folder renamed to <image>: a node can never be added with half an image, and nothing is replaced."""
    final = os.path.join(qemu_dir, g["image"])
    if imagepaths.taken(final):                       # an empty folder a failed download left is not an image (G5)
        raise Already(f"{g['image']} is already here")
    r = opener(g["url"])
    url = r.geturl() if hasattr(r, "geturl") else g["url"]
    if not str(url).startswith("https://"):
        raise RuntimeError("the publisher sent the download elsewhere than an https address: nothing was fetched")
    size = int((getattr(r, "headers", None) or {}).get("Content-Length") or 0)
    if size <= 0:
        raise RuntimeError("the publisher did not say how large the image is: nothing was fetched (the free space cannot be checked)")
    os.makedirs(qemu_dir, exist_ok=True)              # twinax's image folder may not be made yet on this server
    room = (free or (lambda d: shutil.disk_usage(d).free))(qemu_dir)
    need = int(size * ROOM) + (keep if keep is not None else _reserve_bytes())
    if room < need:
        raise RuntimeError(f"not enough free disk for it: {size >> 20} MB needs {need >> 20} MB free (with this machine's reserve), "
                           f"{room >> 20} MB are")
    tmpdir = tempfile.mkdtemp(prefix=TMP_PREFIX, dir=qemu_dir)   # its own: two jobs naming one image never share it
    h, got = hashlib.sha512(), 0
    _set(tid, step="downloading", done=0, total=size)
    try:
        with open(os.path.join(tmpdir, g["file"]), "wb") as f:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                got += len(chunk)
                if got > size:
                    raise RuntimeError("the download is larger than the publisher said: stopped, nothing was installed")
                f.write(chunk); h.update(chunk)
                _set(tid, done=got)
            f.flush()
            os.fsync(f.fileno())                      # on the disk before it can be called whole (review 2, item 2)
        if h.hexdigest() != g["sha512"]:
            raise RuntimeError("the downloaded file does not match its checksum: nothing was installed")
        if imagepaths.taken(final):
            raise Already(f"{g['image']} appeared meanwhile: kept as it is, the download is dropped")
        _fsync_dir(tmpdir)
        os.rename(tmpdir, final)
        _fsync_dir(qemu_dir)                          # the rename itself on the disk: after a crash, whole or not there
    except BaseException:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise


def start(tid, t, engine=_engine, opener=None, qemu_dir=QEMU_DIR, recipes=RECIPES, threaded=True, free=None, keep=None, store=None):
    """Start getting the type's image -> the job's state. A guide type starts nothing (the tile says where to get it).
    Raises Already when the image is here, ValueError when the type names nothing twinax may get."""
    g = (t or {}).get("get") or {}
    how = g.get("how")
    if how == "guide":
        return {"state": "idle", "guide": {"url": g.get("url"), "text": g.get("text")}}
    if how in ("pull", "build") and not IMAGE_OK.match(str(g.get("image") or "")):
        raise ValueError(f"{tid} names no image that can be got")
    if g.get("digest") and not DIGEST_OK.match(str(g["digest"])):
        raise ValueError(f"{tid} names a digest that cannot be used")
    if how == "download" and not (NAME_OK.match(str(g.get("image") or "")) and NAME_OK.match(str(g.get("file") or ""))
                                  and str(g.get("url") or "").startswith("https://") and SHA512_OK.match(str(g.get("sha512") or ""))):
        raise ValueError(f"{tid} names no file that can be downloaded (an https address and its sha512 are needed)")
    if how not in ("pull", "build", "download"):
        raise ValueError(f"{tid} has nothing that can be got for it")
    if installed(t, engine, qemu_dir, store=store):
        raise Already(f"the image of {tid} is already on this server")
    with _lock:
        if (_jobs.get(tid) or {}).get("state") == "running":
            return dict(_jobs[tid])
        _jobs[tid] = {"state": "running", "how": how, "step": "starting", "done": 0, "total": 0, "started": time.time()}

    def work():
        try:
            if how == "pull":
                _pull_own(tid, g, store or own_store())
            elif how == "build":
                _build_own(tid, g, store or own_store(), recipes)
            else:
                _download(tid, g, opener or (lambda u: urllib.request.urlopen(u, timeout=60)), qemu_dir, free, keep)
            _seen.clear()
            if not installed(t, engine, qemu_dir, store=store):
                raise RuntimeError("it finished, but the image is not there: try again")
            _set(tid, state="done", step="ready to use")
        except Exception as e:                            # one sentence, and the tile can be pressed again
            _set(tid, state="failed", reason=(str(e) or type(e).__name__)[:300])
    if threaded:
        threading.Thread(target=work, daemon=True, name=f"getimage-{tid}").start()
    else:
        work()
    return state(tid)



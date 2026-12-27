"""A container image as files a member can run without a container engine (engine step 5b).

twinax's container builder starts a container with the OCI runtime alone (agent/ctr.py). What it needs of an image is its
files, as one archive, and what the image says to run. Both are taken once per image version from where the image is on
this server: twinax lab's own image store (registry.py: pulled from the registry itself, no engine), else a container
engine that still holds it (a Docker on this server). They are served to members like any other image file:

    ensure("alpine:3.20") -> {"key": "alpine_3.20-<version>", "files": [{"file": "rootfs.tar", "size": n}], "cmd": [...], "env": [...], "cwd": "/"}

Kept under <data>/engine/ctr/<key>/ (rootfs.tar + meta.json); <key> ends in the image's version, so a name that now
means another image is exported again under another key, and members never run yesterday's files under today's name."""
import http.client, json, os, re, shutil, threading, time, urllib.parse

import registry

ENGINE = ("127.0.0.1", 4243)                                # the engine's own API on this server (Docker's default there)
ENGINE_DIR = "/var/lib/docker"                              # an engine's own folder: there is (or was) one on this server
_locks, _guard = {}, threading.Lock()
FRESH_S = 10.0                                              # an answer this young is given again without asking the engine: its own
_recent = {}                                                # look at an image costs 16 ms, on every start of every container of a lab
# Past FRESH_S the engine was asked again, and the first container start of every lab (and every start 10 s after the last)
# paid it: 16 ms, up to 98 ms (lane A job 3, 2026-11-27; the first start of each gate run, 2026-11-28 night: process 0.15 to
# 0.19 s against 0.06 to 0.09 for the next). The engine writes its table of names to images (repositories.json, in its own
# folder) at every pull, tag and removal: while that file is unchanged, a name still means the image it meant, and the
# answer is given again at any age. An engine without that file (another image store) keeps the 10 s rule.
_stamp = {}                                                 # api -> the engine's names file (None: it has none), asked once


class ImageError(Exception):
    """The image cannot be turned into files; the message is shown to the user."""


def key(image):
    """The image's folder name: its name with everything a file name cannot hold replaced."""
    k = re.sub(r"[^A-Za-z0-9._+-]", "_", str(image or "")).strip("._")
    if not k:
        raise ImageError(f"bad image name: {image!r}")
    return k[:120]


def _api(method, path, body=None, out=None, timeout=900):
    """One call of the engine's API -> (status, parsed answer or text). With `out`, the answer's body is written to that
    file as it comes (an image's files can be gigabytes). Asked directly: starting the engine's command-line client for
    the same question costs tens of milliseconds, on every start of a container."""
    c = http.client.HTTPConnection(*ENGINE, timeout=timeout)
    try:
        c.request(method, path, None if body is None else json.dumps(body), {"Content-Type": "application/json"} if body is not None else {})
        r = c.getresponse()
        if out and r.status == 200:
            with open(out, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            return 200, ""
        data = r.read()
        try:
            return r.status, json.loads(data) if data else {}
        except ValueError:
            return r.status, data.decode(errors="replace")
    except OSError as e:
        return 0, str(e)
    finally:
        c.close()


def _names_file(api):
    """The engine's table of image names on this server, asked of the engine once (its folder and storage driver)."""
    if api not in _stamp:
        st, inf, f = *api("GET", "/info"), None
        if st == 200 and isinstance(inf, dict) and inf.get("DockerRootDir") and inf.get("Driver"):
            f = os.path.join(str(inf["DockerRootDir"]), "image", str(inf["Driver"]), "repositories.json")
        _stamp[api] = f if f and os.path.isfile(f) else None
    return _stamp[api]


def _names_stamp(api):
    f = _names_file(api)
    try:
        st = os.stat(f) if f else None
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino) if st else None


def forget(root, image):
    """The image was removed: its unpacked copies go too."""
    try:
        k = key(image)
    except ImageError:
        return
    with _guard:
        lock = _locks.setdefault(k, threading.Lock())
    with lock:
        _recent.pop((root, image), None)
        for n in os.listdir(root) if os.path.isdir(root) else []:
            if re.fullmatch(re.escape(k[:100]) + r"-[0-9a-f]{12}", n):
                shutil.rmtree(os.path.join(root, n), ignore_errors=True)


def own_store(root):
    """twinax lab's own image store: the folder the settings chose (TWINAX_OCI_ROOT, what the image list and the backups
    read: audit 12-08, M93, an image listed there was "missing" at its device's start), else beside the exported images
    (<data>/engine/oci beside <data>/engine/ctr)."""
    if os.environ.get("TWINAX_OCI_ROOT"):
        return registry.Store(registry.DEFAULT_ROOT)
    return registry.Store(os.path.join(os.path.dirname(os.path.abspath(root)), "oci"))


def engine_here():
    """Was a container engine ever on this server? Only then is "it did not answer" the reason an image cannot be had."""
    return os.path.isdir(ENGINE_DIR)


def _exported(root, k, image):
    """The export of `image` (key `k`) already in `root`, the newest first, as `ensure` answers it; None if none. Its
    meta names the image: another name with the same key (`a/b:1`, `a_b_1`) is never taken for it (recheck3 note)."""
    try:
        names = [n for n in os.listdir(root) if re.fullmatch(re.escape(k[:100]) + r"-[0-9a-f]{12}", n)]
        names.sort(key=lambda n: os.path.getmtime(os.path.join(root, n, "meta.json")) if os.path.isfile(os.path.join(root, n, "meta.json")) else 0, reverse=True)
    except OSError:
        return None
    for kv in names:
        tar = os.path.join(root, kv, "rootfs.tar")
        try:
            with open(os.path.join(root, kv, "meta.json")) as f:
                meta = json.load(f)
            size = os.path.getsize(tar)
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict) and isinstance(meta.get("cmd"), list) and meta.get("image", image) == image:
            return {"key": kv, "files": [{"file": "rootfs.tar", "size": size}], "cmd": meta["cmd"],
                    "env": meta.get("env") or [], "cwd": meta.get("cwd") or "/"}
    return None


def absent(images, root, api=_api, store=None):
    """Those of `images` that are surely nowhere `ensure` looks: the own store, the engine, an export kept here. Never raises; one in
    doubt is left out, its device's own start says what is wrong. An engine that does not answer is waited for once, 3 s; one that
    refuses the connection cannot give an image to the start that follows either."""
    gone, silent = set(), False
    for image in sorted(images):
        try:
            if (store or own_store(root)).inspect(image) is not None or _exported(root, key(image), image):
                continue
            if not silent:
                st, said = api("GET", f"/images/{urllib.parse.quote(image, safe=':/')}/json", timeout=3)
                silent = st == 0
            if st == 404 or (silent and (not engine_here() or "refused" in str(said))):
                gone.add(image)
        except Exception:
            continue
    return gone


def ensure(image, root, api=_api, now=time.monotonic, store=None):
    """The files and the start command of `image`, exported once per version of it. Raises ImageError with a sentence.
    `store` = the image store asked first (own_store(root) when None); the engine (`api`) only for an image it has not."""
    k = key(image)
    store = store or own_store(root)
    with _guard:
        lock = _locks.setdefault(k, threading.Lock())
    with lock:                                                   # two starts of one image: one export
        hit, stamp = _recent.get((root, image)), (_names_stamp(api), store.stamp())
        # an answer is given again at any age while the table of names it was read from is unchanged (and the other one
        # too: a name pulled into the own store since takes the engine's place)
        if hit and (now() - hit[0] < FRESH_S or (hit[2] == stamp and stamp[1 if hit[3] else 0] is not None)) \
                and os.path.isfile(os.path.join(root, hit[1]["key"], "rootfs.tar")):
            return dict(hit[1])
        info = store.inspect(image)
        own = info is not None
        if not own:
            st, info = api("GET", f"/images/{urllib.parse.quote(image, safe=':/')}/json")
            if st != 200 or not isinstance(info, dict):
                kept = _exported(root, k, image)
                if kept:                                         # its export is the one copy left: an image built in an
                    return kept                                  # engine that is gone, or brought back by a restore (recheck2 R2)
                # the image first: an engine that does not answer (none listening where it was asked) only adds why it
                # could not be looked for there too (look audit prep 12-14: a missing image said only "engine did not answer")
                raise ImageError(f"image {image} is not on this server" if st in (404, 200) or not engine_here()
                                 else f"image {image} is not in twinax's image store, and this server's container engine, "
                                      + (f"asked too, did not answer ({info})" if st == 0 else f"asked too, answered {st}"))
        ver = re.sub(r"[^0-9a-f]", "", str(info.get("Id") or "").split(":")[-1])[:12]
        if not ver:
            raise ImageError(f"image {image} could not be read")
        # the folder (and so the name every member caches it under) carries the image's version: a name that now means
        # another image is another folder, never yesterday's files under today's name
        kv = f"{k[:100]}-{ver}"
        d = os.path.join(root, kv)
        cfg = info.get("Config") or {}
        cmd = [str(x) for x in (cfg.get("Entrypoint") or []) + (cfg.get("Cmd") or [])] or ["/bin/sh"]
        meta = {"id": info.get("Id"), "image": image, "cmd": cmd, "env": [str(x) for x in cfg.get("Env") or []], "cwd": str(cfg.get("WorkingDir") or "/")}
        tar, mfile = os.path.join(d, "rootfs.tar"), os.path.join(d, "meta.json")
        try:
            with open(mfile) as f:
                have = json.load(f)
        except (OSError, ValueError):
            have = {}
        if have.get("id") != meta["id"] or not os.path.isfile(tar):
            os.makedirs(d, exist_ok=True)
            if own:                                              # its layers are files here: put together, no engine asked
                try:
                    store.export(image, tar + ".part")
                except registry.RegistryError as e:
                    raise ImageError(str(e))
            else:
                st, made = api("POST", "/containers/create", {"Image": image, "Cmd": ["true"]})      # never started: only its files are read
                cid = made.get("Id") if st == 201 and isinstance(made, dict) else None
                if not cid:
                    raise ImageError(f"image {image} could not be opened: {str(made)[-160:]}")
                try:
                    st, out = api("GET", f"/containers/{cid}/export", out=tar + ".part")
                finally:
                    api("DELETE", f"/containers/{cid}?force=1")
                if st != 200 or not os.path.isfile(tar + ".part"):
                    try:
                        os.remove(tar + ".part")
                    except OSError:
                        pass
                    raise ImageError(f"the files of image {image} could not be taken out: {str(out)[-160:]}")
            os.replace(tar + ".part", tar)
            with open(mfile + ".tmp", "w") as f:
                json.dump(meta, f)
            os.replace(mfile + ".tmp", mfile)
            for old in os.listdir(root):                         # earlier versions of this name: members that run one hold their own copy
                if old != kv and re.fullmatch(re.escape(k[:100]) + r"-[0-9a-f]{12}", old):
                    shutil.rmtree(os.path.join(root, old), ignore_errors=True)
        got = {"key": kv, "files": [{"file": "rootfs.tar", "size": os.path.getsize(tar)}], "cmd": meta["cmd"], "env": meta["env"], "cwd": meta["cwd"]}
        _recent[(root, image)] = (now(), got, stamp, own)
        return dict(got)

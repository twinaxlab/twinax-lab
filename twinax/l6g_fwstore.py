"""The master's copy of the Windows driver disk (the virtio-win ISO), served to every node like an image (kind
"firmware", image "virtio-win"), so a Windows device gets its driver CD on whichever machine runs it (agent/l6g_firmware).

Where it comes from, by what this machine has: a distro package's copy (Fedora/RHEL `virtio-win`) is used where it is;
else it is fetched once from the virtio-win project's stable release (HTTPS, through the outbound proxy when one is set)
into twinax's image folder. Nobody asks for it: the master fetches it as soon as an image of a family whose definition
wants the driver disk is on it (checked at start and every hour), so the first Windows start already has it. twinax does
not ship the file (its drivers are BSD-3-Clause, NOTICE says where it comes from).
"""
import hashlib, json, logging, os, threading, time, urllib.request

import durable, imagepaths

log = logging.getLogger("twinax.l6g")
KIND, IMAGE, FILE = "firmware", "virtio-win", "virtio-win.iso"
URL = "https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/stable-virtio/virtio-win.iso"
DISTRO = ("/usr/share/virtio-win/virtio-win.iso", "/usr/share/virtio/virtio-win.iso")
MIN_SIZE, MAX_SIZE = 50 << 20, 4 << 30           # an ISO of drivers: far from both
EVERY_S, RETRY_S = 3600, 6 * 3600
RESUMES = 5                                      # a cut download picks up where it stopped, this many times
_lock = threading.Lock()
_state = {"failed_at": 0.0, "error": "", "busy": False}


def is_iso(path):
    """An ISO 9660 image: "CD001" at the first volume descriptor (sector 16, byte 1)."""
    try:
        with open(path, "rb") as f:
            f.seek(16 * 2048 + 1)
            return f.read(5) == b"CD001"
    except OSError:
        return False


DRIVER_DIRS = {b"NETKVM", b"VIOSTOR"}             # the network and disk drivers' folders at the virtio-win disk's root


def _root_names(path):
    """The names at an ISO 9660 image's root (its primary volume descriptor's root directory), upper case, or set()."""
    try:
        with open(path, "rb") as f:
            f.seek(16 * 2048)
            pvd = f.read(2048)
            if len(pvd) < 190 or pvd[0] != 1 or pvd[1:6] != b"CD001":
                return set()
            f.seek(int.from_bytes(pvd[158:162], "little") * 2048)     # the root record: its extent and its length
            data = f.read(min(int.from_bytes(pvd[166:170], "little"), 1 << 20))
    except OSError:
        return set()
    names, pos = set(), 0
    while pos + 33 <= len(data):
        n = data[pos]
        if n == 0:                                       # records never cross a sector: the rest of this one is padding
            pos = (pos // 2048 + 1) * 2048
            continue
        names.add(data[pos + 33:pos + 33 + data[pos + 32]].split(b";")[0].upper())
        pos += n
    return names


def is_driver_disk(path):
    """The virtio-win driver disk: an ISO with the driver folders at its root. Any ISO renamed to its name was taken on
    its size and first bytes and attached to every Windows guest (audit 12-13, BD3-12)."""
    return is_iso(path) and DRIVER_DIRS <= _root_names(path)


def path(root=None, distro=None):
    """The driver ISO the master serves, or None."""
    for p in DISTRO if distro is None else distro:
        if os.path.isfile(p) and is_driver_disk(p):
            return p
    p = os.path.join(imagepaths.dir_of(KIND, IMAGE, root), FILE)
    return p if os.path.isfile(p) and is_driver_disk(p) else None


def path_of(image, name, root=None, distro=None):
    """(path, size) for the cluster's image route; ValueError = not ours, FileNotFoundError = not here (yet)."""
    if image != IMAGE or name != FILE:
        raise ValueError("bad image request")
    p = path(root, distro)
    if not p:
        raise FileNotFoundError(name)
    return p, os.stat(p).st_size


def offer(root=None, distro=None):
    """{"image", "file", "size"} for a device spec, or None while the master has no copy."""
    try:
        p, size = path_of(IMAGE, FILE, root, distro)
    except (OSError, ValueError):
        return None
    return {"image": IMAGE, "file": FILE, "size": size}


def families(names, get):
    """The device families whose definition asks for the driver disk. `get(name)` -> the definition dict or None."""
    import l6g_firmware                         # the agent's module (its folder is on the path, as for selfwatch)
    out = []
    for n in names:
        try:
            d = get(n) or {}
        except Exception:
            continue
        if d.get("type") == "qemu" and l6g_firmware.wants(str(d.get("qemu_options") or ""))["drivers"]:
            out.append(n)
    return out


def needed(fams, root=None, legacy=""):
    """True when an image of one of `fams` is on this machine (image folders are named <family>-<version>)."""
    for r in imagepaths.roots(root, imagepaths.LEGACY if legacy == "" else legacy):
        try:
            names = os.listdir(os.path.join(r, "qemu"))
        except OSError:
            continue
        if any(n.startswith(f + "-") and imagepaths.holds_disks(os.path.join(r, "qemu", n)) for n in names for f in fams):
            return True
    return False


def fetch(root=None, url=URL, opener=urllib.request.urlopen, say=log.info):
    """Download the ISO into twinax's image folder: a .part file, checked (size, ISO header), then renamed. Returns the path.
    Raises OSError/ValueError with a sentence."""
    d = imagepaths.dir_of(KIND, IMAGE, root)
    os.makedirs(d, exist_ok=True)
    final, part = os.path.join(d, FILE), os.path.join(d, FILE + ".part")
    h, n, total = hashlib.sha256(), 0, None
    try:
        with open(part, "wb") as f:
            # a cut connection ends read() with b"" and no error: a cut file was taken for the whole one (lanes 12-09,
            # "not an ISO image"; past 50 MB a cut ISO passed the header check). The size the server gave decides; a
            # cut is resumed from where it stopped (Range), a few times
            for _ in range(RESUMES + 1):
                head = {"User-Agent": "twinax-lab", **({"Range": f"bytes={n}-"} if n else {})}
                with opener(urllib.request.Request(url, headers=head), timeout=60) as r:
                    if n and getattr(r, "status", 206) != 206:
                        raise OSError("the driver disk download was cut and the server cannot resume it: tried again later")
                    size = r.headers.get("Content-Length") if getattr(r, "headers", None) else None
                    if total is None and size and str(size).isdigit():
                        total = int(size)
                    while True:
                        block = r.read(1 << 20)
                        if not block:
                            break
                        n += len(block)
                        if n > MAX_SIZE:
                            raise ValueError("the driver disk download is larger than any driver disk: stopped")
                        h.update(block)
                        f.write(block)
                if total is None or n >= total:
                    break
            if total is not None and n != total:
                raise OSError(f"the driver disk download was cut ({n >> 20} of {total >> 20} MB): tried again later")
        if n < MIN_SIZE or not is_driver_disk(part):
            raise ValueError("the driver disk download is not the virtio-win driver disk")
        os.replace(part, final)
    finally:
        if os.path.exists(part):
            os.unlink(part)
    durable.write(os.path.join(d, "source.json"), json.dumps({"url": url, "sha256": h.hexdigest(), "size": n, "at": int(time.time())}))
    say(f"Windows driver disk fetched ({n >> 20} MB, sha256 {h.hexdigest()[:16]})")
    return final


def ensure(fams, root=None, now=time.time, do_fetch=fetch):
    """Fetch when wanted and missing; a failure waits RETRY_S before the next try. Never raises."""
    with _lock:
        if _state["busy"] or path(root) or not needed(fams, root) or now() - _state["failed_at"] < RETRY_S:
            return False
        _state["busy"] = True
    try:
        do_fetch(root)
        _state["error"] = ""
        return True
    except Exception as e:
        _state["failed_at"], _state["error"] = now(), str(e)[:200]
        log.warning("Windows driver disk not fetched: %s", e)
        return False
    finally:
        _state["busy"] = False


def status(root=None):
    return {"present": bool(path(root)), "busy": _state["busy"], "error": _state["error"]}


def watch(get_names, get_def, sleep=time.sleep):
    """The service's thread: once at start and every hour."""
    def loop():
        while True:
            try:
                ensure(families(get_names(), get_def))
            except Exception as e:
                log.warning("driver disk check: %s", e)
            sleep(EVERY_S)
    threading.Thread(target=loop, daemon=True, name="l6g-fwstore").start()

"""The browser inside a lab (Tools > Web access > Browser) run without a container engine (audit 12-08, M64).

The same Chromium image as before, got by twinax's own image store (registry.py) and run by the OCI runtime (crun, what
every node runs its containers with), as a service unit of its own with the same limits the engine was given (768 MB, a
256 MB /dev/shm). Its image is unpacked once per version (ctrimage export, ctr.unpack); each opening runs on a fresh
copy-on-write layer over it, so nothing of one session reaches the next. Its network is a namespace of its own, empty:
the caller (web.py) puts its one card into the lab's network, as it did with the engine's container.

    present(store) / pull(store) -> thread / start(store, ctr_root, base, run) -> netns path / running(run) / stop(base, run)
`run(argv)` -> (returncode, output)."""
import json, os, shutil, threading

IMAGE = "lscr.io/linuxserver/chromium:latest"
NAME = "evp-browser"                         # its container, its network namespace
UNIT = "twinax-lab-browser"
MEMORY = "768M"
SHM = "262144k"


class BrowserError(RuntimeError):
    """The browser could not be started; the message is for the service log, the caller says a sentence."""


def present(store):
    return store.inspect(IMAGE) is not None


def pull(store):
    """Fetch the image in the background (first time only) -> the thread; its error, if any, is on `thread.error`."""
    def work():
        try:
            store.pull(IMAGE)
        except Exception as e:                                   # said by the next opening's state, never raised here
            t.error = str(e)
    t = threading.Thread(target=work, daemon=True, name="twinax-lab-browser-pull")
    t.error = None
    t.start()
    return t


def _paths(base):
    return {"lower": os.path.join(base, "image"), "wd": os.path.join(base, "run")}


def running(run):
    rc, out = run(["systemctl", "is-active", UNIT])
    return out.strip() in ("active", "activating")


def stop(base, run):
    """Everything of the browser goes: its unit, the runtime's record, its mounted root, its network and its layer."""
    import ctr
    run(["systemctl", "stop", UNIT])
    run(["systemctl", "reset-failed", UNIT])
    rt = ctr.runtime()[1]
    if rt:
        run([rt, f"--root={ctr.STATE_ROOT}", "delete", "--force", NAME])
    wd = _paths(base)["wd"]
    if ctr.mounted(os.path.join(wd, "rootfs")):
        run(["umount", "-l", os.path.join(wd, "rootfs")])
    if os.path.exists(os.path.join(ctr.NETNS_DIR, NAME)):
        run(["ip", "netns", "del", NAME])
    shutil.rmtree(wd, ignore_errors=True)


def config(info):
    """The runtime's configuration: the device configuration every container gets (ctr.config), as the engine ran this
    image (no terminal, its own user ids, a larger /dev/shm), in its own network namespace."""
    import ctr
    spec = ctr.config({"lab": "browser", "node": 0, "name": NAME, "ctr": {**info, "env": list(info.get("env") or []) + ["PUID=1000", "PGID=1000"]}},
                      hostname=NAME)
    spec["process"]["terminal"] = False
    for m in spec["mounts"]:
        if m["destination"] == "/dev/shm":
            m["options"] = [o for o in m["options"] if not o.startswith("size=")] + [f"size={SHM}"]
    spec["linux"]["namespaces"] = [n for n in spec["linux"]["namespaces"] if n["type"] != "network"] + \
        [{"type": "network", "path": os.path.join(ctr.NETNS_DIR, NAME)}]
    return spec


def start(store, ctr_root, base, run):
    """Start the browser -> its network namespace's path. Raises BrowserError with the reason."""
    import ctr, ctrimage
    rt = ctr.runtime()[1]
    if not rt:
        raise BrowserError("this server has no container runtime (crun)")
    try:
        info = ctrimage.ensure(IMAGE, ctr_root, store=store)
    except ctrimage.ImageError as e:
        raise BrowserError(str(e))
    p = _paths(base)
    lower = os.path.join(p["lower"], info["key"])
    why = ctr.unpack(os.path.join(ctr_root, info["key"], "rootfs.tar"), lower, run)
    if why:
        raise BrowserError(f"its image could not be unpacked: {why}")
    for old in os.listdir(p["lower"]):                           # an older version of the image is not kept unpacked
        if old not in (info["key"], info["key"] + ".unpacked"):
            shutil.rmtree(os.path.join(p["lower"], old), ignore_errors=True) if os.path.isdir(os.path.join(p["lower"], old)) \
                else os.remove(os.path.join(p["lower"], old))
    stop(base, run)
    wd = p["wd"]
    for d in ("upper", "work", "rootfs"):
        os.makedirs(os.path.join(wd, d), exist_ok=True)
    rc, out = run(["mount", "-t", "overlay", "overlay", "-o", f"lowerdir={lower},upperdir={wd}/upper,workdir={wd}/work", f"{wd}/rootfs"])
    if rc != 0:
        stop(base, run)
        raise BrowserError(f"its disk layer could not be mounted: {out.strip()[-160:]}")
    rc, out = run(["ip", "netns", "add", NAME])
    if rc != 0:
        stop(base, run)
        raise BrowserError(f"its network namespace could not be made: {out.strip()[-160:]}")
    run(["ip", "-n", NAME, "link", "set", "dev", "lo", "up"])
    with open(os.path.join(wd, "config.json"), "w") as f:
        json.dump(config(info), f)
    rc, out = run(["systemd-run", f"--unit={UNIT}", "--collect", "-p", f"MemoryMax={MEMORY}", "-p", "MemorySwapMax=0",
               "-p", "KillSignal=SIGKILL",                       # its init does not end when asked, and nothing in it is kept
                   rt, f"--root={ctr.STATE_ROOT}", "--cgroup-manager=disabled", "run", "--bundle", wd, NAME])
    if rc != 0:
        stop(base, run)
        raise BrowserError(f"its unit did not start: {out.strip()[-300:]}")
    return os.path.join(ctr.NETNS_DIR, NAME)

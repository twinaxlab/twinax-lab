"""twinax snapshots: per-device snapshots and whole-lab save points.

QEMU, running: the QEMU monitor already sits on the node's serial console (QEMU is started with
`-serial mon:stdio`); Ctrl-A c switches to it, `savevm` / `loadvm` save and restore the whole machine with its RAM.
No start option changes and nothing inside the device. QEMU, stopped: `qemu-img snapshot` on its qcow2 overlays.
IOL and VPCS: their state files in the node folder are copied. Docker: `docker commit`.
A device this server's own agent built (the master is just a node) is snapshotted the same way from the agent's folder
for it: the same monitor commands through the device's QMP socket there, `qemu-img snapshot` on its disks there, its
state files, and a container's own layer as one archive. A device on another machine of the cluster stays out, as before.
A save point is a copy of the lab file plus one snapshot per device plus an entry in the lab's Git history;
restoring one takes a "before-restore" save point first. Long work runs as one job per lab; progress is pushed on
the live channel as {"op": "snapshot", ...} events.
"""
import contextlib, glob, json, logging, os, re, shutil, socket, subprocess, threading, time

import core, durable, engine, labpath, labstore, unl
from jobs import Jobs, Busy
from core import Fail, EXTRA_ROUTES
import live

ROOT = core.DATA + "/snapshots"
NAME_OK = re.compile(r"[A-Za-z0-9_-]{1,40}")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Z0-9]|\r")
SKIP = {"wrapper.txt", ".prepared"}


def _state_file(p):
    """A file of an IOL, VPCS or Dynamips device's folder that a snapshot takes (Dynamips flash aside)."""
    f = os.path.basename(p)
    return (os.path.isfile(p) and not os.path.islink(p) and f not in SKIP
            and not f.endswith((".qcow2", ".sock", ".dyn", ".run")) and os.path.getsize(p) < 64 << 20)
import clusterspec
FLASH = re.compile(clusterspec.DYN_FLASH)                           # a Dynamips router's flash files (agent/dynrun.py FILE_RE)


# ------------------------------------------------------------------ helpers
def lab_ctx(c):
    path = live.lab_file(c.user)
    lab = engine.get(path)
    lab.reload_if_changed()                      # the file may have been replaced since the engine last looked
    return path, lab, lab.tree.getroot().get("id"), c.user["tenant"], core.need_lab(c.user)


def host_agent():
    """The member id of this server's own agent, or None (no cluster, or no agent here)."""
    cl = live._cluster()
    if not cl:
        return None
    try:
        import placement
        h = placement.host_agent(cl.CTL.store.all())
        return h["id"] if h else None
    except Exception:
        return None


def agent_built(lab_id, node):
    """Is this device this server's own agent's: it runs it or is asked to, or it keeps what the device saved?"""
    host = host_agent()
    if not host:
        return False
    cl = live._cluster()
    try:
        if cl.member_of(lab_id, int(node)) == host or host in cl.CTL.holders(lab_id, int(node)):
            return True
    except Exception:
        pass
    return live.agent_holds(lab_id, node) or agent_files(lab_id, node)


def agent_files(lab_id, node):
    """Has this server's agent's folder for the device any regular file (a stopped VPCS's startup.vpc, a day-0 file, a
    disk)? Then that folder is the device's, never "empty" (review of L5, item 4)."""
    try:
        with os.scandir(live.agent_dir(lab_id, node)) as it:
            return any(f.is_file(follow_symlinks=False) for f in it)
    except (OSError, ValueError):
        return False


def node_dir(tenant, lab_id, node):
    """Where the device's own files are on this server: this server's agent's folder for it, the only builder here. A files snapshot of a device the agent held nothing of yet must go there too, where its start reads
    it (second pass 12-08, P-7)."""
    return live.agent_dir(lab_id, node)


def running_here(lab, tenant):
    """The devices of this lab that run on this server: its own agent's (the only builder here)."""
    run = set()
    host = host_agent()
    if host:
        live.need_known(lab)                     # unknown is never "stopped": a restore stopped nothing and swapped a live
        cl, lab_id = live._cluster(), lab.tree.getroot().get("id")      # container's layer (audit 12-13, T-04)
        try:
            run |= {int(n) for n in live.remote_running(lab) if cl.member_of(lab_id, int(n)) == host}
        except Exception as e:
            raise core.Fail(409, f"what runs here could not be read ({e}): try again")
    return run


def qemu_img(agent):
    """The qemu-img for a device's disks: the cluster's own QEMU's for a disk its agent made, else the one on the path."""
    if agent:
        try:
            import twinaxqemu
            return twinaxqemu.bin("qemu-img")
        except Exception:
            pass
    return "qemu-img"


def forget_copy(lab_id, node):
    """A device of this server's agent was put back to an earlier state: the copy of its disk the cluster keeps for a
    Move is of the state before, and must never be what a Move starts from. Forgotten; the agent makes a whole new one."""
    cl = live._cluster()
    if cl:
        try:
            cl.CTL.sync.forget(lab_id, int(node))
        except Exception:
            pass


def thaw(tenant, lab_id, node):
    """A frozen device cannot answer savevm, nor flush its disk, nor take its stop signal: it runs on first."""
    host, cl = host_agent(), live._cluster()
    if host and cl:
        try:
            if cl.member_of(lab_id, int(node)) == host:
                cl.CTL.set_frozen(host, lab_id, int(node), False)
        except Exception:
            pass


def meta_dir(lab_id, node):
    return f"{ROOT}/{lab_id}/nodes/{int(node)}"


def set_aside(lab_id, node):
    """A deleted device's snapshot records (its own and the save points' records of it) leave its number, kept in
    <lab>/deleted/<node>-<time>: a new device given that number never lists them nor restores the old device's NVRAM, layer
    or disk state into itself (final review 12-09, Opus 2). The save points lose that device (the owner's decision: their
    restore names it, never claims it). Called on delete and when a number is given out again. -> True when moved."""
    md = meta_dir(lab_id, node)
    try:
        if not os.listdir(md):
            return False
    except OSError:
        return False
    d = f"{ROOT}/{lab_id}/deleted"
    os.makedirs(d, exist_ok=True)
    dst, n = f"{d}/{int(node)}-{time.strftime('%Y%m%d-%H%M%S')}", 1
    while os.path.exists(dst):
        dst, n = f"{d}/{int(node)}-{time.strftime('%Y%m%d-%H%M%S')}.{n}", n + 1
    os.replace(md, dst)
    return True


def wiped(tenant, lab_id, node):
    """After a wipe: a virtual machine's snapshots were inside the disks that went, so their records go too (listed on, each
    Restore was refused; final audit, agy F-18). Those of other devices are files of their own and can still be put back."""
    if disks(node_dir(tenant, lab_id, node)):
        return                                      # its disks are still here (another machine's copy was wiped)
    for m in list_node(lab_id, node):
        if m.get("kind") == "qemu":
            with contextlib.suppress(FileNotFoundError):
                os.remove(f"{meta_dir(lab_id, node)}/{m['name']}.json")


class Gone(Fail):
    """A snapshot whose device's state is not there any more (its disks went with a delete, or another device has its
    number now): nothing of the device is touched nor started, and the save point's restore names it."""


def check_name(name, new=True):
    if not NAME_OK.fullmatch(str(name or "")):
        raise Fail(400, "name: letters, digits, - and _ only (up to 40)")
    if new and str(name).isdigit():                  # qemu-img takes "2" for the disk's second snapshot, whatever its name
        raise Fail(400, "name: put a letter in it (a disk's snapshots are numbered, so a name of digits can mean another one)")
    return str(name)


def node_of(lab, nid):
    n = unl.view(lab.tree)["nodes"].get(int(nid))
    if not n:
        raise Fail(404, f"no node {nid}")
    return n


def emit(lab, by, **kw):
    try:
        lab.emit({"op": "snapshot", **kw}, by)
    except Exception:
        pass


def run(*cmd, timeout=600):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise Fail(500, f"{os.path.basename(cmd[0])}: {(p.stderr or p.stdout).strip()[-300:]}")
    return p.stdout


# ------------------------------------------------------------------ the QEMU monitor on the serial console
def monitor(tenant, node, cmd, timeout=600, lab_id=None):
    """Run one QEMU monitor command through the node's console and return its output (prompt and echo removed)."""
    port = core.console_dial(tenant, node, lab_id)
    with core.console_lock(tenant, node, lab_id=lab_id):                                  # the console's one lock: no check types in here
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            def read_until(pred, seconds):
                buf, end = b"", time.time() + seconds
                s.settimeout(0.3)
                while time.time() < end:
                    try:
                        chunk = s.recv(65536)
                        if not chunk:
                            break
                        buf += chunk
                        if pred(buf):
                            break
                    except socket.timeout:
                        pass
                return buf
            read_until(lambda b: False, 0.4)                                  # drain what the console already printed
            s.sendall(b"\x01c")
            first = read_until(lambda b: b"(qemu)" in b, 3)
            if b"(qemu)" not in first:                                       # it was already in the monitor: we toggled out
                s.sendall(b"\x01c")
                if b"(qemu)" not in read_until(lambda b: b"(qemu)" in b, 3):
                    raise Fail(502, "the QEMU monitor did not answer on this node's console")
            s.sendall(cmd.encode() + b"\r")
            done = lambda b: b"\n(qemu)" in ANSI.sub("", b.decode(errors="replace")).encode()
            out = read_until(done, timeout)
            if not done(out):                                                # timed out or closed: never taken as done (audit M-12)
                s.sendall(b"\x01c")
                raise Fail(504, f"the QEMU monitor did not finish '{cmd.split()[0]}' in {timeout} s")
            s.sendall(b"\x01c")                                              # back to the device's console
            read_until(lambda b: False, 0.3)
        finally:
            s.close()
    text = ANSI.sub("", out.decode(errors="replace"))
    text = text.split("\n", 1)[1] if "\n" in text else ""                    # drop the echoed command line
    text = text.rsplit("(qemu)", 1)[0]
    if re.search(r"^(Error|Could not|Device '.*' does not)", text.strip(), re.M):
        raise Fail(500, "QEMU: " + text.strip()[-300:])
    return text.strip()


QMP_WAIT_S = 30                # QEMU serves one QMP client at a time (the agent's disk sync looks in every 2 s): our turn comes
COPY_WAIT_S = 300              # a disk copy under way is waited for this long: on a busy server one outlasted 30 s and failed a whole save point (12-25)


SYNC_BITMAP = "twinax-sync"            # the agent's disk sync (agent/sync.py BITMAP)


def drop_sync_bitmaps(ask):
    """QEMU loads no snapshot while a disk has a named dirty bitmap ("Device has active dirty bitmaps": every restore of a
    running device of an agent failed, lane proof 12-06); the agent's disk sync keeps one. Removed in the session that
    then loads (the monitor takes one client at a time, so the sync cannot add it back in between); the sync then finds
    none and starts again with a full copy, which a restored disk needs anyway. `ask(obj, seconds)` -> QMP reply."""
    done = set()
    for n in ask({"execute": "query-named-block-nodes"}, QMP_WAIT_S).get("return") or []:
        name = n.get("node-name")
        if name and name not in done and any(b.get("name") == SYNC_BITMAP for b in n.get("dirty-bitmaps") or []):
            done.add(name)
            r = ask({"execute": "block-dirty-bitmap-remove", "arguments": {"node": name, "name": SYNC_BITMAP}}, QMP_WAIT_S)
            if "error" in r:
                raise Fail(409, f"the disk sync's bitmap on {name} could not be removed before the restore: "
                                f"{(r['error'] or {}).get('desc', r['error'])}")
    return sorted(done)


class CopyBusy(Fail):
    """The disk copy under way never let go: the command was not sent."""
    unsent = True


def qmp_monitor(path, cmd, timeout=600):
    """One QEMU monitor command through the QMP socket of a device this server's agent runs (it starts QEMU with no
    monitor on the console): `human-monitor-command`, the same words and the same answer as the console's monitor.
    The QEMU's copy socket (agent sync.copy_socket) is held for the whole session: the disk copies' lock, so no copy runs
    and no sync bitmap comes back while a snapshot is taken or loaded (review 12-11)."""
    import sync as agent_sync
    lock = agent_sync.copy_socket(path)
    held = None
    if lock and os.path.exists(lock):
        held = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        held.settimeout(COPY_WAIT_S)
        try:
            held.connect(lock)
            if not held.recv(4096):                              # the greeting: the copy before us has left
                raise OSError("it closed")
        except ConnectionRefusedError:                           # a file nobody listens on (an older agent's QEMU): no lock
            held.close()
            held = None
        except OSError as e:
            held.close()
            raise CopyBusy(409, f"a disk copy of this device did not end in {COPY_WAIT_S} s ({e}): try again in a moment")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(QMP_WAIT_S)
        try:
            s.connect(path)
            f = s.makefile("rwb", buffering=0)
        except OSError as e:
            raise Fail(502, f"the device's QEMU did not answer ({e})")
        try:
            def ask(obj, seconds):
                s.settimeout(seconds)
                if obj is not None:
                    f.write(json.dumps(obj).encode() + b"\n")
                while True:                                              # its answer; events may come in between
                    line = f.readline()
                    if not line:
                        raise Fail(502, "the device's QEMU closed its monitor")
                    d = json.loads(line)
                    if "return" in d or "error" in d or "QMP" in d:
                        return d
            try:
                ask(None, QMP_WAIT_S)                                    # the greeting: when the client before us has left
                ask({"execute": "qmp_capabilities"}, QMP_WAIT_S)
                if cmd.split()[:1] == ["loadvm"]:
                    drop_sync_bitmaps(ask)
                got = ask({"execute": "human-monitor-command", "arguments": {"command-line": cmd}}, timeout)
            except (socket.timeout, TimeoutError):
                raise Fail(504, f"the QEMU monitor did not finish '{cmd.split()[0]}' in {timeout} s")
            except (OSError, ValueError) as e:
                raise Fail(502, f"the QEMU monitor did not answer ({e})")
        finally:
            f.close()
    finally:
        s.close()
        if held:
            held.close()
    if "error" in got:
        raise Fail(500, "QEMU: " + str((got["error"] or {}).get("desc") or got["error"])[-300:])
    text = ANSI.sub("", str(got.get("return") or ""))
    if re.search(r"^(Error|Could not|Device '.*' does not)", text.strip(), re.M):
        raise Fail(500, "QEMU: " + text.strip()[-300:])
    return text.strip()


BUSY_TRIES, BUSY_WAIT_S = 5, 2.0       # a disk copy of the agent's sync under way holds the disk for a moment: asked again


def monitor_of(tenant, lab_id, node):
    """ask(cmd, timeout) -> text: the monitor of a running QEMU device, whichever builder runs it."""
    if not agent_built(lab_id, node):
        return lambda cmd, timeout=600: monitor(tenant, node, cmd, timeout, lab_id=lab_id)
    path = os.path.join(live.agent_dir(lab_id, node), "qmp.sock")

    def ask_one(sock, cmd, timeout=600):
        for left in range(BUSY_TRIES, 0, -1):
            try:
                return qmp_monitor(sock, cmd, timeout)
            except Fail as e:
                if left == 1 or not re.search(r"busy|in use|block job", str(getattr(e, "msg", e)), re.I):
                    raise
                time.sleep(BUSY_WAIT_S)
    import l6d_multivm                               # a device of several VMs: a snapshot is taken and loaded on every part
    try:
        parts = l6d_multivm.part_sockets(live.agent_dir(lab_id, node))
    except l6d_multivm.PartsUnknown as e:
        raise Fail(409, f"this device is made of several VMs and {e}: no snapshot is taken or put back on one part alone")
    return l6d_multivm.monitor_all(path, parts, ask_one, Fail)


def vars_store(d):
    """A UEFI device's own variable store when it can hold a snapshot (qcow2, second pass 12-08, P-17): a stopped
    snapshot takes it with the disks, so the device comes back with its boot entries as they were."""
    p = os.path.join(d, "uefi-vars.fd")
    try:
        with open(p, "rb") as f:
            return [p] if f.read(4) == b"QFI\xfb" else []
    except OSError:
        return []


def disks(d):
    # a device of several VMs keeps its other parts' disks in parts/ (L6d): a stopped snapshot is taken, put back and
    # deleted on every part, as a running one is (monitor_all)
    return sorted(glob.glob(d + "/*.qcow2")) + sorted(glob.glob(d + "/parts/*.qcow2"))


def holds_snapshot(agent, f, name):
    """The snapshot's own number in this disk, False when it does not list it, None when qemu-img could not read it.
    -U: a running device's QEMU holds its disk's lock; listing only reads. driver=qcow2: a file that is not qcow2 lists nothing
    (`-f qcow2` says the same to a new qemu-img only: 8.2 refuses the option, and every disk read as "not known", Duet V-31)."""
    opts = "driver=qcow2,file.driver=file,file.filename=" + f.replace(",", ",,")
    try:
        p = subprocess.run([qemu_img(agent), "snapshot", "--image-opts", "-l", "-U", opts], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return next((w[0] for w in map(str.split, p.stdout.splitlines()) if w[1:2] == [name]), False)


def _tar(*args):
    import sync as agent_sync               # the agent's own way to keep a container's layer whole (deleted files, replaced folders)
    try:
        p = subprocess.run(["tar", *args, *agent_sync.TAR_KEEP], capture_output=True, text=True, timeout=agent_sync.TAR_S)
    except (OSError, subprocess.SubprocessError) as e:
        raise Fail(500, f"tar: {e}")
    # exit 1 on create = "a file changed as it was read" (GNU tar): not one moment of the device. Its files are archived
    # stopped or frozen, so nothing may change: such an archive is refused, like any other failure (audit 12-08, M44)
    if p.returncode != 0:
        raise Fail(500, "tar: " + (p.stderr or p.stdout).strip()[-300:])


# ------------------------------------------------------------------ one device
def hold_still(lab_id, node, on):
    """A running device of this server's agent holds still (its unit frozen: RAM kept) while its files are archived, so the
    archive is one moment of it; `on=False` lets it run on. The agent applies the freeze verb at once (cluster.set_frozen)."""
    host, cl = host_agent(), live._cluster()
    if not (host and cl):
        return
    cl.CTL.set_frozen(host, lab_id, int(node), on)
    if not on:
        return
    # asking is not having: the agent applies the verb a moment later, and an archive begun before that is not one moment
    # of the device (audit 12-08, M44: the old platform's snapshot paused the container itself). The kernel says when
    end = time.monotonic() + FREEZE_WAIT_S
    while not frozen_now(lab_id, node):
        if time.monotonic() >= end:
            cl.CTL.set_frozen(host, lab_id, int(node), False)
            raise Fail(409, f"node {node} did not hold still within {FREEZE_WAIT_S} s: no snapshot of it was taken (it runs on)")
        time.sleep(0.05)


FREEZE_WAIT_S = 10


def frozen_now(lab_id, node):
    """Does the kernel hold the device's processes still (its unit's cgroup freezer), on this server?"""
    import twinaxnames
    try:
        r = subprocess.run(["systemctl", "show", "-p", "ControlGroup", "--value", f"{twinaxnames.unit(lab_id, int(node))}.service"],
                           capture_output=True, text=True, timeout=10)
        with open(f"/sys/fs/cgroup{r.stdout.strip()}/cgroup.events") as f:
            return "frozen 1" in f.read()
    except (OSError, subprocess.SubprocessError):
        return False


def on_member(lab_id, nid, tenant=None, running=None):
    """Where the device's disk is when it is not on this server: its member, or None. Snapshots are this server's files only:
    a device on a member was recorded "empty" and its restore wiped the member's real device (audit M-02, 12-04). Not
    from placement alone: a stopped device loses its automatic placement, so also a member that holds it, and, with no
    folder here, the copy a member synced to this server (the next start here uses it; a wipe would forget it)."""
    cl = live._cluster()
    if not cl:
        return None
    host = host_agent()                          # this server's own agent is this server: its devices' disks are here
    m = cl.member_of(lab_id, int(nid))
    if m and m != host:
        return m
    held = [h for h in cl.CTL.holders(lab_id, int(nid)) if h != host]
    if held:
        return held[0]
    if m:
        return None
    # stopped on another machine, which kept its files (a stopped device has no placement, and a VPCS's file or a disk
    # whose copy failed is nowhere else): recorded as "empty, held nothing anywhere", its restore wiped that machine's
    # real device (second pass 12-08, P-6)
    desired = getattr(cl.CTL, "desired", None)                                # a cluster without the record keeps none
    kept_on = getattr(desired, "kept_on", None)
    stops = kept_on(lab_id, int(nid)) if kept_on else {}
    if stops:          # the newest stop's machine, as cfgrunner.machine_config reads it: the first keeper by name could be
        newest = max(stops, key=lambda k: (stops[k], k))   # an older, stale disk, and Save as image wiped the newest one
        return None if newest == host else newest           # with it (audit 12-13, A2-01); newest here: the disk is here
    keepers = getattr(desired, "keepers", None)
    kept = [k for k in keepers(lab_id, int(nid)) if k != host] if keepers else []
    if kept:
        return kept[0]
    if tenant is not None and int(nid) not in (running if running is not None else set()) \
            and not os.path.isdir(node_dir(tenant, lab_id, nid)) and cl.CTL.sync.as_of(lab_id, int(nid)) is not None:
        return "a member (its last copy is kept on this server)"
    return None


def _not_on_member(lab_id, nid, what, tenant=None, running=None):
    m = on_member(lab_id, nid, tenant, running)
    if m:
        try:                                         # the member's name, not its internal id (round 4 note)
            m = live._cluster().CTL._name_of(m) or m
        except Exception:
            pass
        raise Fail(409, f"node {nid}'s disk is on another machine of the cluster ({m}): {what} is for devices whose disk is on "
                        "this server (move it here, or start it here once)")
    host = host_agent()
    if host and int(nid) not in (running or ()) and live._cluster().CTL.owes_wipe(host, lab_id, int(nid)):
        raise Fail(409, f"node {nid}'s disk is an old one, about to be deleted: start the device once before {what}")


def _has_data(lab_id, tenant, nid, kind):
    """Does the device hold anything a wipe would lose: files in its folder here, or its container."""
    d = node_dir(tenant, lab_id, nid)
    if os.path.isdir(d) and any(os.scandir(d)):
        return True
    if host_agent() and (agent_files(lab_id, nid) or live.agent_holds(lab_id, nid)):    # what the agent here keeps of it,
        return True                                                                       # wherever node_dir points
    return False


def take_node(lab, lab_id, tenant, nid, name, by, running=None):
    """One device's snapshot; one that fails takes back what it had written, its cause said. A re-take that fails touches
    nothing of the snapshot it was to replace."""
    rec, undo = f"{meta_dir(lab_id, nid)}/{name}", []
    fresh = not os.path.exists(rec + ".json")
    try:
        return _take_node(lab, lab_id, tenant, nid, name, by, running, undo)
    except Exception as err:
        for p in [rec + ".json.part", rec + ".layer.tar.part", rec + ".files.part"] + ([rec + ".layer.tar", rec + ".files"] if fresh else []):
            shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.path.exists(p) and os.remove(p)
        for fn in undo if fresh else ():
            try:
                fn()
            except Exception as e:
                logging.warning("device %s may still hold the failed snapshot %s: %s", nid, name, e)
                try:                                         # listed among its snapshots, to delete there; never to restore
                    n = node_of(lab, nid)
                    durable.write(rec + ".json", json.dumps({"name": name, "node": int(nid), "node_name": n.get("name"), "type": n.get("type"),
                                  "created": int(time.time()), "by": by, "kind": "qemu", "ram": False, "running": True, "size_mb": 0, "incomplete": True}))
                except Exception:
                    logging.exception("the record of the failed snapshot %s of device %s was not written", name, nid)
                raise Fail(getattr(err, "code", 500), f"{getattr(err, 'msg', err)}; device {nid} may still hold {name}: delete it in its snapshots") from err
        raise


def _drop_state(tenant, lab_id, nid, name):
    """A running QEMU's snapshot off its disks; raises when one still lists it, or does not say (l6d_multivm.monitor_all)."""
    thaw(tenant, lab_id, nid)                       # a frozen QEMU does not answer
    monitor_of(tenant, lab_id, nid)(f"delvm {name}", 120)


def _drop_disks(lab_id, tenant, nid, name):
    d = node_dir(tenant, lab_id, nid)
    for f in disks(d) + vars_store(d):
        subprocess.run([qemu_img(agent_built(lab_id, nid)), "snapshot", "-d", name, f], capture_output=True)


def _take_node(lab, lab_id, tenant, nid, name, by, running, undo):
    running = running_here(lab, tenant) if running is None else running
    _not_on_member(lab_id, nid, "a snapshot", tenant, running)
    n = node_of(lab, nid)
    thaw(tenant, lab_id, nid)                       # a frozen QEMU cannot answer savevm, nor flush its disk for the copy
    agent = agent_built(lab_id, nid)                # this server's own agent built it: its files are in the agent's folder
    d, md = node_dir(tenant, lab_id, nid), meta_dir(lab_id, nid)
    os.makedirs(md, exist_ok=True)
    meta = {"name": name, "node": int(nid), "node_name": n.get("name"), "type": n.get("type"), "created": int(time.time()),
            "by": by, "ram": False, "running": int(nid) in running, "size_mb": 0}
    t = n.get("type")
    if not os.path.isdir(d) and (t != "docker" or agent):
        meta["kind"] = "empty"
    elif t == "qemu":
        meta["kind"] = "qemu"
        if int(nid) in running:
            ask = monitor_of(tenant, lab_id, nid)
            undo.append(lambda: _drop_state(tenant, lab_id, nid, name))
            try:
                said = ask(f"savevm {name}") or ""
            except CopyBusy:
                if not glob.glob(d + "/parts/*.qcow2"):      # never sent: nothing to take back (of several VMs, the first may have it)
                    undo.clear()
                raise
            info = ask("info snapshots", 30)
            if not re.search(rf"\s{re.escape(name)}\s", info):                  # recorded only when QEMU lists it (audit M-12)
                why = said.strip() if re.search(r"(?i)error|not support|cannot", said) else info.strip()   # QEMU's own reason
                raise Fail(500, f"QEMU did not keep the snapshot {name}: " + why[-200:])
            m = re.search(rf"^\S*\s+{re.escape(name)}\s+(\d+(?:\.\d+)?)\s*([KMG])i?B", info, re.M)
            meta["ram"] = True
            if m:
                meta["size_mb"] = round(float(m.group(1)) * {"K": 1 / 1024, "M": 1, "G": 1024}[m.group(2)])
        else:
            if not disks(d):
                meta["kind"] = "empty"
            undo.append(lambda: _drop_disks(lab_id, tenant, nid, name))
            for f in disks(d) + vars_store(d):
                subprocess.run([qemu_img(agent), "snapshot", "-d", name, f], capture_output=True)    # replace a same-named one
                run(qemu_img(agent), "snapshot", "-c", name, f)
    elif t == "docker" and agent:               # a container of this server's agent: what it changed is its own layer, a folder
        upper, dst = os.path.join(d, "upper"), f"{md}/{name}.layer.tar"
        if not os.path.isdir(upper):
            meta["kind"] = "empty"
        else:
            meta["kind"] = "layer"
            live_ = int(nid) in running             # a running container is frozen around its archive, always let go after
            try:
                if live_:
                    hold_still(lab_id, nid, True)
                _tar("--create", "--file", dst + ".part", "-C", upper, ".")
            finally:
                if live_:
                    hold_still(lab_id, nid, False)
            os.replace(dst + ".part", dst)
            meta["size_mb"] = round(os.path.getsize(dst) / 1048576, 2)
    elif t == "docker":
        meta["kind"] = "empty"                  # no agent holds it: it never started
    else:                                                                           # iol, vpcs, dynamips: state files
        meta["kind"] = "files"
        # into <name>.files.part, then swapped: removed first, a re-take that failed half-way lost the copy it replaced,
        # and its restore then deleted the device's NVRAM for files that were not there (audit 12-13, A2-08)
        dst = f"{md}/{name}.files"
        part, old = dst + ".part", dst + ".old"
        if not os.path.isdir(dst) and os.path.isdir(old):
            os.rename(old, dst)                 # a swap a crash cut: its whole copy back first, never removed below
        shutil.rmtree(part, ignore_errors=True)
        os.makedirs(part)
        for f in os.listdir(d):
            p = os.path.join(d, f)
            if FLASH.fullmatch(f) and os.path.isfile(p):                              # a Dynamips router's flash: a file of its full
                run("cp", "--sparse=always", "--preserve=mode,timestamps", p, part)  # size that holds little, copied with its holes
            elif _state_file(p):
                shutil.copy2(p, part)
        shutil.rmtree(old, ignore_errors=True)
        if os.path.isdir(dst):
            os.rename(dst, old)
        os.rename(part, dst)
        shutil.rmtree(old, ignore_errors=True)
        meta["size_mb"] = round(sum(os.path.getsize(os.path.join(dst, f)) for f in os.listdir(dst)) / 1048576, 2)
    if meta.get("kind") == "empty":
        # 2 = the device held nothing anywhere when this was taken (its folder here, what the agent keeps of it, its
        # container): only such a record restores by a wipe once the device has data (audit 12-08, M54: every "empty"
        # record was refused then, also the baseline taken before a first boot). True = "empty" by an earlier version
        meta["checked"] = 2 if not _has_data(lab_id, tenant, nid, t) else True
    with open(f"{md}/{name}.json.part", "w") as fh:          # whole or the one before: never a torn record (A2-08)
        json.dump(meta, fh)
    os.replace(f"{md}/{name}.json.part", f"{md}/{name}.json")
    return meta


def power(lab, tenant, labname, nid, action):
    """The engine's own verb, waited for: wanted state, order and events as for any Start or Stop. `here`: the device's
    disk was just put back on this server, so a start is never placed on another machine."""
    got = live.verb_and_wait(lab, action, [int(nid)], {"tenant": tenant, "username": "twinax", "lab": labname, "role": "admin"}, here=True)
    return got.get(int(nid), (False, ""))[0]


def _start_again(meta, lab, tenant, labname, nid):
    """The restored device started as it was: one that did not start is said, never "restored" with it down (12-09, C4)."""
    return meta if power(lab, tenant, labname, nid, "start") else {**meta, "down": True}


def _must(lab, tenant, labname, nid, action):
    """A stop or wipe a restore cannot go on without: when it did not happen (it failed, or a later verb such as a Start
    took its place) the restore stops here, before any disk is touched (review of 5a, item 10)."""
    if not power(lab, tenant, labname, nid, action):
        raise Fail(409, f"node {nid} was not {'stopped' if action == 'stop' else 'wiped'} (it failed, or a later Start or Stop "
                        "took its place): nothing was restored")


def restore_node(lab, lab_id, tenant, labname, nid, name, by):
    md = meta_dir(lab_id, nid)
    try:
        meta = json.load(open(f"{md}/{name}.json"))
    except (OSError, ValueError):
        raise Fail(404, f"no snapshot {name} for node {nid}")
    if meta.get("incomplete"):
        raise Fail(409, f"snapshot {name} of node {nid} was never finished: it can only be deleted")
    # a record of another device that had this number (one deleted before its records were set aside): its NVRAM, layer
    # or disk state never goes into a device of another type (final review 12-09, Opus 2)
    if lab is not None and meta.get("type") and node_of(lab, nid).get("type") != meta["type"]:
        raise Gone(409, f"snapshot {name} is of an earlier {meta['type']} device numbered {nid}, not of this one: nothing was restored")
    here = running_here(lab, tenant)
    _not_on_member(lab_id, nid, "restoring a snapshot", tenant, here)
    running = int(nid) in here
    agent = agent_built(lab_id, nid)
    d, kind = node_dir(tenant, lab_id, nid), meta["kind"]
    if kind == "qemu":
        # its state is inside its own disks: a device deleted since lost them (M122 wipes them everywhere), and a blank
        # boot is never called "restored" (final review 12-09, Opus 1). Known before anything is stopped or changed
        ds = disks(d)
        held = [holds_snapshot(agent, f, name) for f in ds]
        if not ds or all(h is False for h in held):
            raise Gone(409, f"node {nid}: its disks were deleted with the device (or no longer hold snapshot {name}): its "
                            "state could not be restored; it was neither changed nor started")
        # one that cannot be read: refused before the device is stopped (it stayed off when `-a` then failed); a running one
        # with its memory in the snapshot asks QEMU itself first, which knows its own disks
        unread = next((os.path.basename(f) for f, h in zip(ds, held) if h is None), "")
        if unread and not (meta.get("ram") and running and not name.isdigit()):
            raise Fail(409, f"node {nid}: {unread} could not be read, so whether it holds snapshot {name} is not known: it was left as it is")
        if any(h is False for h in held):                # never one disk of two put back (Duet B-413)
            raise Fail(409, f"node {nid}: {os.path.basename(ds[held.index(False)])} is not in snapshot {name} (a disk added since): it was left as it is")
    thaw(tenant, lab_id, nid)                       # a frozen QEMU cannot load its RAM snapshot, nor take its stop signal
    if kind == "empty":
        # an "empty" record never wipes a device that holds files now: one written before 2026-12-04 may say so for a device
        # whose data was elsewhere (a member, a failed docker commit: audit N-6), and one of lane L5 for a stopped device of
        # this server's agent whose folder it did not read (review of L5, item 4). Wipe is the verb for starting from nothing
        if meta.get("checked") != 2 and _has_data(lab_id, tenant, nid, node_of(lab, nid).get("type") if lab is not None else None):
            raise Fail(409, f"snapshot {name} holds nothing for node {nid}, and the device has data now: nothing was "
                            "restored (use Wipe to start it from nothing)")
        if running:
            _must(lab, tenant, labname, nid, "stop")
        _must(lab, tenant, labname, nid, "wipe")
    elif kind == "qemu":
        loaded = False
        if meta.get("ram") and running and name.isdigit():      # QEMU's loadvm takes "2" for its second one, as qemu-img does
            meta = {**meta, "note": "its memory could not be restored (a snapshot named by a number): its disks were restored and it was restarted"}
        elif meta.get("ram") and running:
            try:
                monitor_of(tenant, lab_id, nid)(f"loadvm {name}")
                loaded = True
            except Fail as e:
                if unread:                               # and its disks cannot be put back either: never stopped for nothing
                    raise Fail(409, f"node {nid}: its memory could not be loaded and {unread} could not be read: snapshot {name} was not restored. "
                                    "Restart the device if it no longer answers")
                # the running QEMU does not take the saved RAM (the device was started since with other hardware, e.g. its
                # cards' ROM size, review 12-07): its disks as they were, and a fresh boot, instead of nothing restored
                logging.warning("snapshot %s of node %s: RAM state not loaded (%s): disks restored, device restarted",
                                name, nid, str(getattr(e, "msg", e))[:200])
                meta = {**meta, "note": "its memory could not be restored on the device as it runs now: its disks were restored and it was restarted"}
        if not loaded:
            if running:
                _must(lab, tenant, labname, nid, "stop")
            own = (lambda f: holds_snapshot(agent, f, name) or "no-such") if name.isdigit() else lambda f: name     # one from before the rule
            for f in disks(d):
                run(qemu_img(agent), "snapshot", "-a", own(f), f)
            for f in vars_store(d):                  # a snapshot from before P-17 has none there: its variables stay as now
                subprocess.run([qemu_img(agent), "snapshot", "-a", own(f), f], capture_output=True)
            if agent:                                # forgotten while it is stopped: after the start, the agent's new copy of
                forget_copy(lab_id, nid)             # it was dropped too and its stop then failed (lanes 12-09, l6d_6)
            if meta.get("ram") and not running:      # nothing to load its memory into: said, with how to get it (Duet B-412)
                meta = {**meta, "off": True, "note": "it was off: its disks were restored and it was started without its memory; restore again while it runs to get that back"}
            if meta.get("running"):
                meta = _start_again(meta, lab, tenant, labname, nid)
        elif agent:                                  # RAM loaded in the running QEMU: forgotten after, so no copy of the
            forget_copy(lab_id, nid)                 # state before it is taken for the one after
    elif kind == "layer":                       # a container of this server's agent: its own layer as it was
        if running:
            _must(lab, tenant, labname, nid, "stop")
        d = live.agent_dir(lab_id, nid)
        upper, aside, new = (os.path.join(d, x) for x in ("upper", "upper.before-restore", "upper.restoring"))
        # A swap a cut left half-way is put right first: the layer that was live is in `aside` while `upper` is missing
        # or is a half-extracted one. Before, a retry deleted `aside`, the original, and could then leave the partial
        # layer in place (Codex part 3, A14). The saved layer is now extracted whole beside the live one, and only then
        # swapped in by two renames
        if os.path.isdir(aside):
            shutil.rmtree(upper, ignore_errors=True)
            os.replace(aside, upper)
        shutil.rmtree(new, ignore_errors=True)
        try:
            os.makedirs(new)
            _tar("--extract", "--file", f"{md}/{name}.layer.tar", "-C", new)
        except (OSError, Fail):
            shutil.rmtree(new, ignore_errors=True)
            raise                               # the live layer was never touched
        if os.path.isdir(upper):
            os.replace(upper, aside)
        os.replace(new, upper)
        shutil.rmtree(aside, ignore_errors=True)
        forget_copy(lab_id, nid)
        if meta.get("running") or running:
            meta = _start_again(meta, lab, tenant, labname, nid)
    elif kind == "docker":
        # an image in the old platform's Docker, which is never on a twinax server: refused before anything is stopped,
        # changed or wiped (audit 12-08, M43: the device's state was wiped, then its start failed on the missing image)
        raise Fail(409, f"snapshot {name} of node {nid} was kept as an image of the old platform's Docker "
                        f"({meta.get('image')}), which is not on this server: nothing was restored")
    else:
        if running:
            _must(lab, tenant, labname, nid, "stop")
        src = f"{md}/{name}.files"
        if not os.path.isdir(src) and os.path.isdir(src + ".old"):
            src += ".old"                                     # a swap a crash cut between its two renames: the copy is whole
        os.makedirs(d, exist_ok=True)
        had = set(os.listdir(src))
        for f in os.listdir(d):                # what a snapshot takes and this one did not hold came after it: a VLAN
            p = os.path.join(d, f)             # database, a saved VPCS config, day-0's done mark (Antigravity 8)
            if f not in had and ((FLASH.fullmatch(f) and os.path.isfile(p)) or _state_file(p)):
                os.remove(p)
        for f in os.listdir(src):
            if FLASH.fullmatch(f):
                run("cp", "--sparse=always", "--preserve=mode,timestamps", os.path.join(src, f), d)
            else:
                shutil.copy2(os.path.join(src, f), d)
        if agent:
            forget_copy(lab_id, nid)
        if meta.get("running") or running:
            meta = _start_again(meta, lab, tenant, labname, nid)
    return meta


def delete_node_snap(lab_id, tenant, nid, name, lab=None):
    md = meta_dir(lab_id, nid)
    try:
        meta = json.load(open(f"{md}/{name}.json"))
    except (OSError, ValueError):
        raise Fail(404, "no such snapshot")
    if meta["kind"] == "qemu":
        if lab is not None and int(nid) in running_here(lab, tenant):
            _drop_state(tenant, lab_id, nid, name)          # its record stays when its state does: it can be deleted again
        else:
            _drop_disks(lab_id, tenant, nid, name)
    shutil.rmtree(f"{md}/{name}.files", ignore_errors=True)
    for f in (f"{md}/{name}.layer.tar", f"{md}/{name}.json"):
        try:
            os.remove(f)
        except FileNotFoundError:
            if f.endswith(".json"):
                raise


def list_node(lab_id, nid):
    out = []
    for f in sorted(glob.glob(meta_dir(lab_id, nid) + "/*.json")):
        try:
            out.append(json.load(open(f)))
        except (OSError, ValueError):
            pass
    return sorted(out, key=lambda m: -m["created"])


# ------------------------------------------------------------------ jobs
JOBS = Jobs()


def start_job(lab_id, label, fn):
    try:
        return JOBS.start(lab_id, label, fn)
    except Busy as e:
        raise Fail(409, str(e))


# ------------------------------------------------------------------ save points
def points_dir(lab_id):
    return f"{ROOT}/{lab_id}/points"


def list_points(lab_id):
    out = []
    for f in sorted(glob.glob(points_dir(lab_id) + "/*/meta.json"), reverse=True):
        try:
            out.append(json.load(open(f)))
        except (OSError, ValueError):
            pass
    return out


def drop_point_snaps(lab, lab_id, tenant, nodes, pid):
    """A save point's snapshots off its devices -> what to say of the ones that still hold theirs ("" when none does)."""
    left = []
    for nid in nodes:
        try:
            delete_node_snap(lab_id, tenant, int(nid), f"sp-{pid}", lab)
        except Exception as e:
            if getattr(e, "code", None) != 404:             # 404: it has none (on another machine, or deleted before)
                logging.warning("save point %s: its snapshot of device %s was not deleted: %s", pid, nid, e)
                left.append(str(nid))
    return f"device(s) {', '.join(left)} still hold its snapshot sp-{pid}: delete it in each one's own snapshots" if left else ""


def take_point(lab, path, lab_id, tenant, labname, label, by, j=None):
    pid = time.strftime("%Y%m%d-%H%M%S")
    while os.path.exists(f"{points_dir(lab_id)}/{pid}"):
        time.sleep(1); pid = time.strftime("%Y%m%d-%H%M%S")
    d = f"{points_dir(lab_id)}/{pid}"
    os.makedirs(d)
    snaps, size = {}, 0
    try:
        lab.flush()
        shutil.copy2(path, d + "/lab.yaml")
        running = running_here(lab, tenant)
        nodes = sorted(unl.view(lab.tree)["nodes"])
        for i, nid in enumerate(nodes, 1):
            if j is not None:
                j["step"] = f"{i}/{len(nodes)}"
            emit(lab, by, action="take", point=pid, step=i, of=len(nodes))
            if on_member(lab_id, nid, tenant, running):      # kept as it runs there: a restore leaves it alone (audit M-02)
                snaps[str(nid)] = {"kind": "elsewhere", "ram": False, "running": False}
                continue
            m = take_node(lab, lab_id, tenant, nid, f"sp-{pid}", by, running)
            snaps[str(nid)] = {"kind": m["kind"], "ram": m["ram"], "running": m["running"]}
            size += m.get("size_mb") or 0
        commit = None
        try:
            import auto
            commit = auto.commit_lab(lab_id, labname, f"save point: {label}", None, by).get("commit")
        except Exception:
            pass
        meta = {"id": pid, "label": label, "created": int(time.time()), "by": by, "nodes": snaps, "size_mb": round(size), "commit": commit}
        away = sorted(int(n) for n, v in snaps.items() if v["kind"] == "elsewhere")
        if away:                                         # said, never silent (review of M-02)
            meta["elsewhere"] = away
        durable.write(d + "/meta.json", json.dumps(meta))
    except Exception as e:                           # no half save point stays: what it took of each device goes, its cause is said
        if j is not None:
            j["step"] = "it failed: taking back what it saved"
        left = drop_point_snaps(lab, lab_id, tenant, [n for n, v in snaps.items() if v["kind"] != "elsewhere"], pid)
        shutil.rmtree(d, ignore_errors=True)
        if left:
            raise Fail(getattr(e, "code", 500), f"{getattr(e, 'msg', e)}; {left}")
        raise
    emit(lab, by, action="taken", point=pid, label=label)
    return meta


def restore_point(lab, path, lab_id, tenant, labname, pid, by, j=None):
    d = f"{points_dir(lab_id)}/{pid}"
    try:
        meta = json.load(open(d + "/meta.json"))
    except (OSError, ValueError):
        raise Fail(404, "no such save point")
    kept_lab = labstore.read(d + ("/lab.yaml" if os.path.exists(d + "/lab.yaml") else "/lab.unl"))    # .unl: taken before labs were YAML
    saved = kept_lab.view()["nodes"]
    # the restore replaces the lab file: a device running on a member that the save point does not have would leave the
    # lab, and the orphan sweep would wipe its disk there, with no copy anywhere (review of M-02, 12-04). Before anything:
    here = running_here(lab, tenant)
    lost = [int(n) for n in sorted(unl.view(lab.tree)["nodes"]) if int(n) not in {int(x) for x in saved} and on_member(lab_id, n, tenant, here)]
    if lost:
        raise Fail(409, f"node(s) {', '.join(map(str, lost))} run on another machine of the cluster and are not in this save "
                        "point: move them to this server or delete them first; nothing was restored")
    kept = _old_empty_with_data(saved, lab_id, tenant, pid, meta)      # decided before anything is touched (review of N-6)
    old = _old_docker(lab_id, pid, meta)       # restore_node refuses these: left as they are, never a restore cut half-way
    take_point(lab, path, lab_id, tenant, labname, f"before-restore {meta['label']}"[:60], by, j)
    running = running_here(lab, tenant)
    for nid in sorted(running - set(saved)):                                  # nodes the save point does not have
        _must(lab, tenant, labname, nid, "stop")
    lab.flush()
    kept_lab.tree.getroot().set("name", labpath.name(path))            # its name now: it may have been renamed since (Duet B-404)
    tmp = f"{os.path.dirname(path)}/.{os.path.basename(path)}.twinax-restore.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(kept_lab.to_yaml())
    os.chmod(tmp, 0o644)
    if os.getuid() == 0:
        try:
            st = os.stat(os.path.dirname(path))              # the lab folder's owner, as labs.py: never a fixed account name
            os.chown(tmp, st.st_uid, st.st_gid)              # (no www-data on most distros; full review 12-06, D2)
        except OSError:
            pass
    os.replace(tmp, path)
    lab._pending = []                                                         # the saved file wins over unsaved edits
    lab.reload_if_changed()
    left, cold, off, gone, down, failed = [], [], [], [], [], {}
    for i, (nid, info) in enumerate(sorted(meta["nodes"].items(), key=lambda kv: int(kv[0])), 1):
        if j is not None:
            j["step"] = f"restore {i}/{len(meta['nodes'])}"
        emit(lab, by, action="restore", point=pid, step=i, of=len(meta["nodes"]))
        if info.get("kind") == "elsewhere" or on_member(lab_id, nid, tenant, here):    # never wiped from here (audit M-02)
            left.append(int(nid))
            continue
        if int(nid) in kept or int(nid) in old:
            continue
        # a device deleted since: its records were set aside with it, or its disks went (final review 12-09, Opus 1):
        # named, neither touched nor started, never "restored"
        if not os.path.exists(f"{meta_dir(lab_id, int(nid))}/sp-{pid}.json"):
            gone.append(int(nid))
            continue
        try:
            m = restore_node(lab, lab_id, tenant, labname, int(nid), f"sp-{pid}", by)
            if m.get("off"):
                off.append(int(nid))
            elif m.get("note"):
                cold.append(int(nid))                      # its RAM state could not be loaded: disks restored, restarted
            if m.get("down"):
                down.append(int(nid))
        except Gone:
            gone.append(int(nid))
        except Exception as e:                             # the others go on: a stop here left a lab of two moments and said
            why = str(getattr(e, "msg", None) or e)[:200]  # "nothing was restored" (final audit B-14)
            logging.warning("save point %s: node %s was not restored: %s", pid, nid, why)
            failed[int(nid)] = why.replace(": nothing was restored", "")
    emit(lab, by, action="restored", point=pid, label=meta["label"])
    named = [f"{(saved.get(n) or saved.get(str(n)) or {}).get('name') or 'node'} (node {n})" for n in gone]
    return (f"restored save point {meta['label']}"
            + (f"; {', '.join(named)} deleted since this save point: back in the lab with its cables and settings, as a new "
               "device (its disks went with the delete), not started" if gone else "")    # (helper item 14: it read as left out)
            + (f"; node(s) {', '.join(map(str, cold))}: their memory could not be restored on the devices as they run now, "
               "their disks were restored and they were restarted" if cold else "")
            + (f"; node(s) {', '.join(map(str, off))}: they were off: their disks were restored and they were started without their memory; "
               "restore again while they run to get that back" if off else "")
            + "".join(f"; {(saved.get(n) or saved.get(str(n)) or {}).get('name') or 'node'} (node {n}) was NOT restored: {why}" for n, why in failed.items())
            + (f"; node(s) {', '.join(map(str, down))} were restored but did not start again: start them" if down else "")
            + (f"; node(s) {', '.join(map(str, left))} on other machines were left as they are" if left else "")
            + (f"; node(s) {', '.join(map(str, kept))} were left as they are: this save point recorded them as empty "
               "and they hold data now (use Wipe to start them from nothing)" if kept else "")
            + (f"; node(s) {', '.join(map(str, old))} were left as they are: this save point kept them as images of the old "
               "platform's Docker, which is not on this server" if old else ""))


def _old_docker(lab_id, pid, meta):
    """Nodes whose record in this save point is an image of the old platform's Docker (kind "docker"): restore_node
    refuses them, so a save point's restore leaves them as they are and says so (review of Part 8 step 2, item 1)."""
    out = []
    for nid in sorted(meta["nodes"], key=int):
        try:
            if json.load(open(f"{meta_dir(lab_id, int(nid))}/sp-{pid}.json")).get("kind") == "docker":
                out.append(int(nid))
        except (OSError, ValueError, AttributeError):
            continue
    return out


def _old_empty_with_data(saved, lab_id, tenant, pid, meta):
    """Nodes whose record in this save point is "empty" and that hold data now: never wiped by the restore (audit N-6; any
    "empty" record since the review of L5, item 4), and known before the lab file is replaced. The type
    is the save point's own (a node deleted since is not in the lab any more: review round 2, item 1)."""
    out = []
    for nid in sorted(meta["nodes"], key=int):
        try:
            rec = json.load(open(f"{meta_dir(lab_id, int(nid))}/sp-{pid}.json"))
        except (OSError, ValueError):
            continue
        if rec.get("kind") == "empty" and rec.get("checked") != 2 and \
                _has_data(lab_id, tenant, int(nid), (saved.get(int(nid)) or saved.get(str(nid)) or {}).get("type")):
            out.append(int(nid))
    return out


def delete_point(lab, lab_id, tenant, pid):
    d = f"{points_dir(lab_id)}/{pid}"
    try:
        meta = json.load(open(d + "/meta.json"))
    except (OSError, ValueError):
        raise Fail(404, "no such save point")
    left = drop_point_snaps(lab, lab_id, tenant, meta["nodes"], pid)
    shutil.rmtree(d, ignore_errors=True)
    if left:
        raise Fail(409, f"the save point is deleted, but {left}")


# ------------------------------------------------------------------ routes
def r_node_list(c):
    _, lab, lab_id, _, _ = lab_ctx(c)
    return list_node(lab_id, int(c.q.get("node") or 0))


def r_node_take(c):
    live.can_edit(c.user)
    _, lab, lab_id, tenant, _ = lab_ctx(c)
    name, nid = check_name(c.body.get("name")), int(c.body.get("node") or 0)
    node_of(lab, nid)
    by = c.user["username"]
    return start_job(lab_id, f"snapshot {name}", lambda j: take_node(lab, lab_id, tenant, nid, name, by) and f"snapshot {name} taken")


def r_node_restore(c):
    live.can_edit(c.user)
    _, lab, lab_id, tenant, labname = lab_ctx(c)
    name, nid = check_name(c.body.get("name"), new=False), int(c.body.get("node") or 0)
    by = c.user["username"]
    return start_job(lab_id, f"restore {name}", lambda j: (lambda m: f"restored {name}" + (f" ({m['note']})" if m.get("note") else "")
                                                         + ("; it did not start again: start it" if m.get("down") else ""))(restore_node(lab, lab_id, tenant, labname, nid, name, by)))


def r_node_delete(c):
    live.can_edit(c.user)
    _, lab, lab_id, tenant, _ = lab_ctx(c)
    name, j = check_name(c.body.get("name"), new=False), JOBS.state(lab_id)
    if name.startswith("sp-") and j["running"]:           # a save point under way is not listed yet: this may be one of its own
        raise Fail(409, f"{j['label']} is still running: try again when it is done")
    delete_node_snap(lab_id, tenant, int(c.body.get("node") or 0), name, lab)
    return {"deleted": c.body.get("name")}


def r_jobs(c):
    _, _, lab_id, _, _ = lab_ctx(c)
    return JOBS.state(lab_id)


def r_points(c):
    _, _, lab_id, _, _ = lab_ctx(c)
    return list_points(lab_id)


def r_point_take(c):
    live.can_edit(c.user)
    path, lab, lab_id, tenant, labname = lab_ctx(c)
    label = re.sub(r"[^\w .,:()+-]", "", str(c.body.get("label") or "").strip())[:60] or time.strftime("save point %H:%M")
    by = c.user["username"]
    def taken(j):
        m = take_point(lab, path, lab_id, tenant, labname, label, by, j)
        n = len(m.get("elsewhere") or [])
        return f"save point {label} taken" + (f"; {n} device(s) on other machines of the cluster are not in it (move them here to include them)" if n else "")
    return start_job(lab_id, f"save point {label}", taken)


def r_point_restore(c):
    live.can_edit(c.user)
    path, lab, lab_id, tenant, labname = lab_ctx(c)
    pid = str(c.body.get("id") or "")
    if not re.fullmatch(r"\d{8}-\d{6}", pid):
        raise Fail(400, "bad save point id")
    core.lab_lock_gate(path)                  # it replaces the lab file whole: never on a locked lab (review D6)
    by = c.user["username"]
    return start_job(lab_id, "restore save point", lambda j: restore_point(lab, path, lab_id, tenant, labname, pid, by, j))


def r_point_delete(c):
    live.can_edit(c.user)
    _, lab, lab_id, tenant, _ = lab_ctx(c)
    pid = str(c.body.get("id") or "")
    if not re.fullmatch(r"\d{8}-\d{6}", pid):
        raise Fail(400, "bad save point id")
    delete_point(lab, lab_id, tenant, pid)
    return {"deleted": pid}


def r_point_size(c):
    """Rough size of a new save point: RAM of running QEMU devices plus their disks' growth."""
    _, lab, lab_id, tenant, _ = lab_ctx(c)
    running = running_here(lab, tenant)
    mb = 0
    for nid, n in unl.view(lab.tree)["nodes"].items():
        if n.get("type") == "qemu" and nid in running:
            mb += int(n.get("ram") or 0)
    free = shutil.disk_usage(core.DATA).free >> 20
    return {"estimate_mb": mb, "free_mb": free}


EXTRA_ROUTES[("GET", "/snap/node")] = r_node_list
EXTRA_ROUTES[("POST", "/snap/node/take")] = r_node_take
EXTRA_ROUTES[("POST", "/snap/node/restore")] = r_node_restore
EXTRA_ROUTES[("POST", "/snap/node/delete")] = r_node_delete
EXTRA_ROUTES[("GET", "/snap/jobs")] = r_jobs
EXTRA_ROUTES[("GET", "/snap/points")] = r_points
EXTRA_ROUTES[("POST", "/snap/points/take")] = r_point_take
EXTRA_ROUTES[("POST", "/snap/points/restore")] = r_point_restore
EXTRA_ROUTES[("POST", "/snap/points/delete")] = r_point_delete
EXTRA_ROUTES[("GET", "/snap/points/size")] = r_point_size

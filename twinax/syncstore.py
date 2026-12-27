"""The master's copy of every device disk that runs on a cluster member (plan 4).

    S = SyncStore(dir, run)                  # run(cmd) -> (rc, output); qemu-img goes through it (a fake in tests)
    S.receive(lab, node, disk, gen, seq, kind, path, base)   # kind "full" | "inc"; path = the uploaded .part file
    S.state(lab, node)                       # {disk: {gen, seq, at, bytes}} or {}
    S.as_of(lab, node)                       # time of the oldest disk's last sync, None = never synced
    S.overlay_path(lab, node, disk)          # the merged copy, None when absent

Layout: <dir>/<lab>/<node>/<disk>/overlay.qcow2 + meta.json. A full replaces the overlay; an increment (inc-<seq>.qcow2) is
written into it, and a crash meanwhile is repaired by writing the same increment again (sweep). A repeated
`seq` is acknowledged without being applied again; a gap answers the seq expected so the agent resends from there; a new
`gen` (the device's QEMU restarted) must begin with a full. Design: spec 5.6, 5.12; the cluster plan 4 (sync) of 2026-11-21."""
import contextlib
import glob, json, logging, os, re, shutil, sys, threading, time

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import qcow2  # noqa: E402  (the agent's header reader: one reader of the format for both sides)

ROOM_KEEP = 2 << 30                                # a copy never takes the last 2 GB of the disk it is on (as cluster.SYNC_FREE_KEEP)
log = logging.getLogger("cluster")
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


class SyncError(Exception):
    """The upload cannot be taken; the message goes back to the agent (and the log)."""


class SyncStore:
    def __init__(self, d, run, now=time.time):
        self.dir, self.run, self.now, self.lock = d, run, now, threading.Lock()     # guards only the table of device locks
        self._tried = {}                                   # a cut copy -> when it was last given its increment again (_heal)
        self._merging = set()                              # copies an increment is being written into: whole again in a moment
        self._copying = 0                                  # bytes the applies under way will still write (under self.lock)
        self._locks, self._forgetting = {}, set()          # labs whose copies are being removed: no upload starts in them
        os.makedirs(d, exist_ok=True)
        self.sweep()

    def _lock(self, lab, node):
        """One lock per device (audit M-29): an increment copies the whole overlay and runs qemu-img commit under it, so a
        store-wide lock made every start and stop on every member wait behind one big disk. Only that device waits now."""
        with self.lock:
            return self._locks.setdefault((str(lab), int(node)), threading.Lock())

    def _dir(self, lab, node, disk=None):
        for part in (lab, str(int(node)), disk):
            if part is not None and not NAME_OK.match(part):
                raise SyncError("bad name")
        return os.path.join(self.dir, lab, str(int(node)), *([disk] if disk else []))

    PUBLISHING = "publishing"            # beside a disk's copy while its file and its record are being replaced together

    def sweep(self):
        """Stale `.part` files (a transfer or apply that died) are never trusted; nor a copy whose file and record were
        replaced half-way (its mark is there): the file and the record went out of step, and a seed tag given before
        named other contents (Codex part 3, A13). Such a copy is dropped: the next copy from its machine is a full one.
        One an increment was being written into gets that increment again, whole, and is good."""
        for root, _, files in os.walk(self.dir):
            if self.PUBLISHING in files and not self._merge_again(root):
                for f in ("overlay.qcow2", "meta.json", self.PUBLISHING):
                    with contextlib.suppress(OSError):
                        os.remove(os.path.join(root, f))
            for f in files:
                if f.endswith(".part"):
                    try:
                        os.remove(os.path.join(root, f))
                    except OSError:
                        pass
            if "overlay.qcow2" in files and not self._publishing_now(root):      # a copy from before the names were kept
                meta = self._meta(root)
                names = self._image(os.path.join(root, "overlay.qcow2"), meta, known=True) if meta and not meta.get("images") else {}
                if names.get("images"):
                    with contextlib.suppress(OSError):
                        self._write_meta(root, {**meta, **names})

    def _merge_again(self, d):
        """The increment a crash (or an error) cut while it was written into the copy: the same clusters once more. -> done?"""
        try:
            with open(os.path.join(d, self.PUBLISHING)) as f:
                m = json.load(f)
            inc = os.path.join(d, os.path.basename(m["inc"]))
            # pointed at this copy first, always: one left by a cut could still name the image itself (Duet V-15)
            if self.run(["qemu-img", "rebase", "-u", "-b", os.path.join(d, "overlay.qcow2"), "-F", "qcow2", inc])[0] != 0 \
                    or self.run(["qemu-img", "commit", "-q", "-d", inc])[0] != 0:
                return False
            self._merged(d, m["meta"])
            return True
        except (OSError, ValueError, KeyError, TypeError):   # a mark of a file being replaced: empty
            return False

    def _heal(self, lab, node, d):
        """A copy an increment was cut in, seen with nobody writing it: the increment once more, beside the asker, every 5
        minutes until it holds. It read as "no copy" until the service's next start, all of its data here (Duet V-22)."""
        now = time.monotonic()
        with self.lock:
            if now - self._tried.get(d, -1e9) < 300:
                return
            self._tried[d] = now

        def again():
            with self._lock(lab, node):
                if lab not in self._forgetting and self._publishing_now(d) and self._merge_again(d):
                    log.info("sync: the copy of %s/%s cut half-way is whole again", str(lab)[:8], node)
        try:
            if os.path.getsize(os.path.join(d, self.PUBLISHING)):   # empty: a whole file being replaced, nothing to repair with
                threading.Thread(target=again, daemon=True, name="sync-heal").start()
        except OSError:                                           # its mark is gone: whole meanwhile
            pass

    def _merged(self, d, meta):
        self._write_meta(d, {**meta, "bytes": os.path.getsize(os.path.join(d, "overlay.qcow2"))})
        self._publishing(d, False)
        for f in os.listdir(d):
            if f.startswith("inc-"):
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(d, f))

    def _publishing(self, d, on, said=None):
        p = os.path.join(d, self.PUBLISHING)
        if on:
            with open(p + ".part", "w") as f:
                if said:
                    json.dump(said, f)
                    f.flush()
                    os.fsync(f.fileno())
            os.replace(p + ".part", p)
        else:
            with contextlib.suppress(FileNotFoundError):
                os.remove(p)

    def _meta(self, d):
        try:
            with open(os.path.join(d, "meta.json")) as f:
                m = json.load(f)
            return m if isinstance(m, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_meta(self, d, meta):
        tmp = os.path.join(d, "meta.json.part")
        with open(tmp, "w") as f:
            json.dump(meta, f)
        os.replace(tmp, os.path.join(d, "meta.json"))

    def receive(self, lab, node, disk, gen, seq, kind, path, base=None, may=None):
        """Take one uploaded file. -> {"ok": True, "seq": n}; a wrong seq answers {"ok": False, "expect": n}. Raises SyncError.
        may(seeded) -> bool, asked under the lock with whether this disk waits for a Move's start: False refuses the upload
        (PermissionError), never between the check and the copy (review round 5, non-blocking b)."""
        if not NAME_OK.match(str(gen)) or kind not in ("full", "inc", "same") or int(seq) < 0:
            raise SyncError("bad upload")
        self._dir(lab, node, disk)                         # a bad name is refused before a lock is made for it
        with self._lock(lab, node):
            if lab in self._forgetting:                    # a first upload of a device while its whole lab is removed (round 2, 9)
                raise SyncError("its lab is being removed")
            if may is not None and not may(disk in self.seed_disks(lab, node)):
                raise PermissionError("that device was moved away from this member: its copy here waits for the new machine")
            d = self._dir(lab, node, disk)
            os.makedirs(d, exist_ok=True)
            meta = self._meta(d)
            half = self._publishing_now(d)                 # an increment was cut while written into it: only that one repairs it
            if half and (kind == "same" or kind == "inc" and (meta.get("gen") != gen or int(seq) != int(meta.get("seq", 0)) + 1)):
                return {"ok": False, "expect": 0, "need": "full"}
            if kind == "same":                             # at a stop, nothing changed since this copy: it is the state of the
                if meta.get("gen") != gen or int(meta.get("seq", -1)) != int(seq) or \
                        not os.path.exists(os.path.join(d, "overlay.qcow2")):   # stop (recheck F4); else the whole copy is asked
                    return {"ok": False, "expect": 0, "need": "full"}
                self._write_meta(d, {**meta, "at": self.now()})
                return {"ok": True, "seq": int(seq)}
            if kind == "full":
                if int(seq) != 0:
                    raise SyncError("a full copy is seq 0")
                part = os.path.join(d, "overlay.qcow2.part")
                shutil.move(path, part)
                self._rebase(part, base, names=meta.get("images"))
                names = self._image(part, meta, known=not base)
                self._publishing(d, True)                 # the file and its record change together, or the copy is dropped
                os.replace(part, os.path.join(d, "overlay.qcow2"))
                for f in os.listdir(d):
                    if f.startswith("inc-"):
                        os.remove(os.path.join(d, f))
                self._clear_seed(lab, node, disk)             # the device runs somewhere new and this disk is its own copy now:
                                                              # only this disk (a QEMU device's data.tar is not its disk, 12-02)
            else:
                if meta.get("gen") != gen or not os.path.exists(os.path.join(d, "overlay.qcow2")):
                    return {"ok": False, "expect": 0, "need": "full"}
                have = int(meta.get("seq", 0))
                if int(seq) <= have:
                    return {"ok": True, "seq": have}              # already applied: acknowledge, never apply twice
                if int(seq) != have + 1:
                    return {"ok": False, "expect": have + 1}
                self._apply(d, path, base, {"gen": gen, "seq": int(seq), "at": self.now(), **self._image(os.path.join(d, "overlay.qcow2"), meta, known=True)}, half)
                return {"ok": True, "seq": int(seq)}
            size = os.path.getsize(os.path.join(d, "overlay.qcow2"))
            self._write_meta(d, {"gen": gen, "seq": int(seq), "at": self.now(), "bytes": size, **names})
            self._publishing(d, False)
            return {"ok": True, "seq": int(seq)}

    @staticmethod
    def file_id(path):
        st = os.stat(path)
        return f"{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"

    def _image(self, over, meta, known=False):
        """{"images": {folder's name: its file}} for a copy's record: every name its image had. The same file under another
        folder name is a rename (Duet V-6). `known`: a disk that was here before: its name as recorded stays, and an image
        file that came after the last copy is not its own (reader U1 to U3: another image may have the name by now). "" for
        a name whose image is in doubt: no file is ever equal to it, so such a copy is refused, never put on another."""
        was = (qcow2.info(over) or {}).get("backing")
        names = dict(meta.get("images") or {})
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):     # gone from here already, or a damaged name: what the record says
            name = qcow2.image_of(was)
            if name:
                now = self.file_id(was)
                if name not in names:
                    names[name] = "" if known and os.stat(was).st_ctime > meta.get("at", 0) else now
                elif self._alike(names[name], now):
                    names[name] = now
                elif not known:
                    names[name] = ""
        return {"images": names}

    def follow_image(self, lab, node, disk, base):
        """Before a machine fetches the copy: its image's folder was renamed here since. Named X still, the start there was
        refused with "wipe it", though the work is all here (Duet V-6)."""
        with self._lock(lab, node):
            d = self._dir(lab, node, disk)
            over, meta = os.path.join(d, "overlay.qcow2"), self._meta(d)
            was = (qcow2.info(over) or {}).get("backing") if base and os.path.exists(over) and not self._publishing_now(d) else None
            if was and qcow2.image_of(was) != qcow2.image_of(base) and self._renamed(qcow2.image_of(was), base, meta.get("images")):
                self._rebase(over, base, names=meta["images"])
                self._write_meta(d, {**meta, "images": {**meta["images"], qcow2.image_of(base): self.file_id(base)}})

    def image_renewed(self, was, now):
        """An image file was written anew with the same bytes (a shrink): the copies made over it know it as it is now."""
        for p in glob.glob(os.path.join(glob.escape(self.dir), "*", "*", "*", "meta.json")):
            d = os.path.dirname(p)
            lab, node = d.split(os.sep)[-3:-1]
            with contextlib.suppress(OSError, ValueError), self._lock(lab, node):      # its device deleted meanwhile
                names = self._meta(d).get("images") or {}
                if was in names.values():
                    self._write_meta(d, {**self._meta(d), "images": {k: now if v == was else v for k, v in names.items()}})

    def other_image(self, lab, node, disk, base):
        """Is `base` another image than the one the device's copy here was made over under that name?"""
        name, names = qcow2.image_of(base), self._meta(self._dir(lab, node, disk)).get("images") or {}
        try:
            return name in names and not self._alike(names[name], self.file_id(base))
        except OSError:
            return True

    @staticmethod
    def _alike(a, b):
        """The same file by its size and date: a folder put back from a backup has another place on the disk."""
        return bool(a) and a.partition(":")[2] == b.partition(":")[2]

    def _renamed(self, was, base, names):
        try:
            return bool(names) and names.get(was) == self.file_id(base)       # another image may have the old name by now
        except OSError:
            return False

    def _rebase(self, part, base, runs=None, names=None):
        """The agent's copy has the agent's backing path; on the master the backing is the image here (unsafe: no data read).
        A copy made over another image than the device has now keeps that one's name: pointed at the new one, the next start
        elsewhere would take it for a disk of the new image (final audit, Duet A-607). `runs`: the image the machine runs the
        disk over now. The device's own: that machine found it to be the same file (launcher._same_image), its folder renamed."""
        now = qcow2.image_of(base)
        was = qcow2.image_of((qcow2.info(part) or {}).get("backing")) if base else None
        if was and now and was != now and runs != now and not self._renamed(was, base, names):
            base = os.path.join(os.path.dirname(os.path.dirname(base)), was, os.path.basename(base))
            if not os.path.isfile(base):
                return
        if base:
            rc, out = self.run(["qemu-img", "rebase", "-u", "-b", base, "-F", self._format(base), part])
            if rc != 0:
                raise SyncError(f"could not point the copy at its image: {out.strip()[-200:]}")

    def _format(self, base):
        """The image's own format: a vMX ships a raw disk named hdc.qcow2, and a copy pointed at it as qcow2 could never
        take an increment (lane l6d, 12-07). qcow2 by its header; anything else as qemu-img reads it."""
        try:
            with open(base, "rb") as f:
                if f.read(4) == b"QFI\xfb":
                    return "qcow2"
        except OSError:
            return "qcow2"                                 # not readable here: as before
        rc, out = self.run(["qemu-img", "info", "--output=json", base])
        try:
            return json.loads(out)["format"] if rc == 0 else "raw"
        except (ValueError, KeyError, TypeError):
            return "raw"

    def _apply(self, d, inc, base, meta, half):
        """Write the increment's clusters into the copy, in place. The whole copy was written once more beside itself for each
        one: a guest that logs a line a minute cost an 8 GB disk 11 TB of writes a day (final audit, Duet A-505)."""
        over, keep = os.path.join(d, "overlay.qcow2"), os.path.join(d, f"inc-{meta['seq']}.qcow2")
        need = qcow2.allocated(inc)                        # what it takes unpacked (it is sent compressed)
        need = os.path.getsize(over) if need is None else need
        runs = qcow2.image_of((qcow2.info(inc) or {}).get("backing"))
        with self.lock:
            free = shutil.disk_usage(d).free - ROOM_KEEP - self._copying
            if need > free:
                raise SyncError(f"no room on the server to renew this copy: it needs {need >> 20} MB, {max(free, 0) >> 20} MB can be used")
            self._copying += need
            self._merging.add(d)                           # readers go on seeing the copy (state); a fetch of it waits (overlay_path)
        try:
            was = self._stamp(over)
            try:
                shutil.move(inc, keep + ".part")
                # pointed at the copy before it takes its name: one cut in between was committed at the next start into what
                # the agent had it over, the image every device of that kind reads (Duet V-15)
                rc, out = self.run(["qemu-img", "rebase", "-u", "-b", over, "-F", "qcow2", keep + ".part"])
                if rc == 0:
                    os.replace(keep + ".part", keep)                        # never over the one a cut merge still needs, half
            except OSError:                                                 # a full disk: its room back
                with contextlib.suppress(OSError):
                    os.remove(keep + ".part")
                raise
            if rc != 0:
                with contextlib.suppress(OSError):
                    os.remove(keep + ".part")
            else:                                                           # never a commit of an increment still pointed at the
                self._publishing(d, True, {"inc": os.path.basename(keep), "meta": meta})      # agent's own image path (12-07)
                rc, out = self.run(["qemu-img", "commit", "-q", "-d", keep])
                if rc != 0 and base and self._stamp(over) == was:           # a copy pointed at its image in the wrong format (taken
                    try:                                                    # before 12-07: a raw image as qcow2) is pointed again, once
                        self._rebase(over, base, runs, meta.get("images"))
                        was = self._stamp(over)
                        rc, out = self.run(["qemu-img", "commit", "-q", "-d", keep])
                    except SyncError as e:
                        rc, out = 1, str(e)
            if rc != 0:
                if not half and self._stamp(over) == was:                   # nothing was written: the copy is whole, as before
                    self._publishing(d, False)
                    with contextlib.suppress(OSError):
                        os.remove(keep)
                elif os.path.exists(keep) and self._merge_again(d):         # cut half-way (killed, its time limit): once more, now
                    return
                raise SyncError(f"could not apply the increment: {out.strip()[-200:]}")
            self._merged(d, meta)
        finally:
            with self.lock:
                self._copying -= need
                self._merging.discard(d)

    @staticmethod
    def _stamp(path):
        st = os.stat(path)
        return st.st_size, st.st_mtime_ns

    def state(self, lab, node):
        base = self._dir(lab, node)
        out = {}
        try:
            names = os.listdir(base)
        except OSError:
            return out
        for disk in names:
            d = os.path.join(base, disk)
            # asked twice: a merge that ends between the two reads takes its mark with it
            hidden = self._publishing_now(d) and d not in self._merging and self._publishing_now(d)
            if hidden:
                self._heal(lab, node, d)
            m = self._meta(d)
            if m and os.path.exists(os.path.join(d, "overlay.qcow2")) and not hidden:
                out[disk] = {k: m.get(k) for k in ("gen", "seq", "at", "bytes")}
        return out

    def note_kind(self, lab, node, kind):
        """The device's type, written when a copy arrives (it is placed then): read back after a Move released it."""
        d = self._dir(lab, node)
        if kind and self.kind(lab, node) != kind:
            os.makedirs(d, exist_ok=True)
            tmp = os.path.join(d, f"kind.{threading.get_ident()}.part")
            with open(tmp, "w") as f:
                f.write(str(kind))
            os.replace(tmp, os.path.join(d, "kind"))

    def note_from(self, lab, node, mid, guess=False):
        """The machine whose copy this is (written with each copy taken): a start anywhere else starts from it (review 12-07).
        `guess`: no machine said so, the device was only placed there (Controller.note_origins)."""
        d = self._dir(lab, node)
        if mid and (self.came_from(lab, node) != mid or self.guessed(lab, node) != guess):
            os.makedirs(d, exist_ok=True)
            if guess:                                     # before the name: cut between the two, it is never taken for sure
                self._put(d, "from.guess", "")
            self._put(d, "from", str(mid))
            if not guess:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(d, "from.guess"))

    def note_taken(self, lab, node, disk, mid):
        """`mid` sent this disk: the copy is its own from now on. A copy whose machine was not known (or a guess) becomes
        known disk by disk: the first file sent (a config file, seconds into a start) says nothing of the disks still here,
        which the same machine may have yet to fetch (readers 12-15, K5)."""
        with self._lock(lab, node):
            d, src = self._dir(lab, node), self.came_from(lab, node)
            if src is None or self.guessed(lab, node):
                left = sorted(x for x in self.state(lab, node) if x != disk)
            else:
                left = [x for x in self.unsure(lab, node) if x != disk] if src == mid else []
            if left != self.unsure(lab, node) or src is None or self.guessed(lab, node):
                os.makedirs(d, exist_ok=True)
                self._put(d, "from.unsure", "".join(x + "\n" for x in left))     # before the name, as the guess is
            self.note_from(lab, node, mid)

    def unsure(self, lab, node):
        """The disks of this copy that no machine is known to have sent: all of them when its machine is not known or only
        a guess; else the ones left over from then."""
        have = sorted(self.state(lab, node))
        if self.came_from(lab, node) is None or self.guessed(lab, node):
            return have
        try:
            with open(os.path.join(self._dir(lab, node), "from.unsure")) as f:
                listed = f.read().split("\n")
        except OSError:
            return []
        return [x for x in have if x in listed]

    def _put(self, d, name, text):
        tmp = os.path.join(d, f"{name}.{threading.get_ident()}.part")
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, os.path.join(d, name))

    def guessed(self, lab, node):
        return os.path.exists(os.path.join(self._dir(lab, node), "from.guess"))

    def came_from(self, lab, node):
        try:
            with open(os.path.join(self._dir(lab, node), "from")) as f:
                return f.read().strip() or None
        except OSError:
            return None

    def kind(self, lab, node):
        try:
            with open(os.path.join(self._dir(lab, node), "kind")) as f:
                return f.read().strip() or None
        except OSError:
            return None

    def as_of(self, lab, node, disks_only=None):
        """When the oldest copy was taken. For a QEMU device (disks_only; None = by the type noted at its last copy): its
        disks, never its data.tar (a config disk's files): a device whose real disk never reached the master is not
        "synced" (review 12-02 items 2, and round 2: asked after a Move released it, the type was read from nowhere)."""
        s = self.state(lab, node)
        if disks_only is None:
            disks_only = self.kind(lab, node) == "qemu"
        if disks_only:
            s = {d: v for d, v in s.items() if d != "data.tar"}
        return min(v["at"] for v in s.values()) if s else None

    def overlay_path(self, lab, node, disk):
        """None also while its file and record are replaced together: a reader then took the new file with the old
        record's time (or, after a failed record write, until the next start drops it; final review 12-09, C26). An increment
        being written into it is waited for."""
        d = self._dir(lab, node, disk)
        p = os.path.join(d, "overlay.qcow2")
        with self._lock(lab, node):
            return p if os.path.exists(p) and not self._publishing_now(d) else None

    def _publishing_now(self, d):
        return os.path.exists(os.path.join(d, self.PUBLISHING))

    def labs(self):
        """Lab ids that have copies here (the master removes them when the lab is gone)."""
        try:
            return [l for l in os.listdir(self.dir) if NAME_OK.match(l) and os.path.isdir(os.path.join(self.dir, l))]
        except OSError:
            return []

    def times(self, lab):
        """{node: time of its oldest disk's last sync} for every device of the lab that has a copy (the popups' "synced N min ago")."""
        base = os.path.dirname(self._dir(lab, 0))
        try:
            nodes = [n for n in os.listdir(base) if n.isdigit()]
        except OSError:
            return {}
        out = {}
        for n in nodes:
            at = self.as_of(lab, int(n))
            if at is not None:
                out[int(n)] = at
        return out

    # ---- "start from the synced copy": set by the user's Move, used by the next start, cleared once a new copy replaces it
    # The seed file lists the disks still to be fetched, one per line; each disk leaves it when the new machine's own full
    # copy of that disk arrives (review 12-02 item 1: one disk's copy cleared all, and a moved QEMU device booted blank).
    # An empty file (written before 12-02) means every disk the copy holds.
    def mark_seed(self, lab, node):
        with self._lock(lab, node):                   # one writer at a time: a full copy may land at the press of Move
            d = self._dir(lab, node)
            os.makedirs(d, exist_ok=True)
            self._write_seed(d, sorted(self.state(lab, node)) or ["*"])

    def _write_seed(self, d, disks):
        tmp = os.path.join(d, f"seed.{threading.get_ident()}.part")
        with open(tmp, "w") as f:
            f.write("".join(x + "\n" for x in disks))
        os.replace(tmp, os.path.join(d, "seed"))

    def _seed_list(self, d):
        try:
            with open(os.path.join(d, "seed")) as f:
                return [x.strip() for x in f if x.strip()]
        except OSError:
            return None

    def seed_disks(self, lab, node):
        """Disk files to start from the synced copy (empty = start as usual)."""
        listed = self._seed_list(self._dir(lab, node))
        if listed is None:
            return []
        have = self.state(lab, node)
        return sorted(disk for disk in have if not listed or "*" in listed or disk in listed)

    def seed_with_tags(self, lab, node):
        """(disks to start from, {disk: "gen:seq:at"}) read together under the lock: a full copy landing between two reads
        would name a copy no longer listed (review round 4, item 5)."""
        with self._lock(lab, node):
            seed = self.seed_disks(lab, node)
            return seed, {d: t for d, (t, _) in self.tags(lab, node).items() if d in seed}

    def tags(self, lab, node):
        """{disk: ("gen:seq:at", at)}: which copy each disk of it is, and when it was taken."""
        return {d: (f"{m.get('gen')}:{m.get('seq')}:{m.get('at')}", m.get("at")) for d, m in self.state(lab, node).items()}

    def clear_seed(self, lab, node, disk=None):
        """Disk `disk` is fetched (or replaced by the new machine's own copy); None: all of them."""
        with self._lock(lab, node):
            self._clear_seed(lab, node, disk)

    def _clear_seed(self, lab, node, disk=None):
        d = self._dir(lab, node)
        listed = self._seed_list(d)
        if listed is None:
            return
        if disk is not None:
            left = [x for x in (listed if listed and "*" not in listed else sorted(self.state(lab, node))) if x != disk]
            if left:
                self._write_seed(d, left)
                return
        try:
            os.remove(os.path.join(d, "seed"))
        except OSError:
            pass

    def forget(self, lab, node=None):
        """The device (or the whole lab) is gone for good: its copies go too."""
        if node is None and not NAME_OK.match(lab):
            raise SyncError("bad name")
        if node is not None:
            with self._lock(lab, node):
                shutil.rmtree(self._dir(lab, node), ignore_errors=True)
            return
        with self.lock:                                   # the whole lab: every device of it that has a lock, in one order
            self._forgetting.add(lab)
            held = [self._locks[k] for k in sorted(self._locks) if k[0] == str(lab)]
        for l in held:
            l.acquire()
        try:
            shutil.rmtree(os.path.join(self.dir, lab), ignore_errors=True)
        finally:
            for l in reversed(held):
                l.release()
            with self.lock:
                self._forgetting.discard(lab)

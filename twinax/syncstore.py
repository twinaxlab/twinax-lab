"""The master's copy of every device disk that runs on a cluster member (plan 4).

    S = SyncStore(dir, run)                  # run(cmd) -> (rc, output); qemu-img goes through it (a fake in tests)
    S.receive(lab, node, disk, gen, seq, kind, path, base)   # kind "full" | "inc"; path = the uploaded .part file
    S.state(lab, node)                       # {disk: {gen, seq, at, bytes}} or {}
    S.as_of(lab, node)                       # time of the oldest disk's last sync, None = never synced
    S.overlay_path(lab, node, disk)          # the merged copy, None when absent

Layout: <dir>/<lab>/<node>/<disk>/overlay.qcow2 + meta.json + inc-<seq>.qcow2 (last KEEP, for rollback). A full replaces the
overlay; an increment is applied to a copy (`.part`) and renamed over it, so a crash leaves the old copy whole. A repeated
`seq` is acknowledged without being applied again; a gap answers the seq expected so the agent resends from there; a new
`gen` (the device's QEMU restarted) must begin with a full. Design: spec 5.6, 5.12; the cluster plan 4 (sync) of 2026-11-21."""
import contextlib
import json, os, re, shutil, threading, time

KEEP = 3                                           # increments kept per disk
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


class SyncError(Exception):
    """The upload cannot be taken; the message goes back to the agent (and the log)."""


class SyncStore:
    def __init__(self, d, run, now=time.time):
        self.dir, self.run, self.now, self.lock = d, run, now, threading.Lock()     # guards only the table of device locks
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
        named other contents (Codex part 3, A13). Such a copy is dropped: the next copy from its machine is a full one."""
        for root, _, files in os.walk(self.dir):
            if self.PUBLISHING in files:
                for f in ("overlay.qcow2", "meta.json", self.PUBLISHING):
                    with contextlib.suppress(OSError):
                        os.remove(os.path.join(root, f))
            for f in files:
                if f.endswith(".part"):
                    try:
                        os.remove(os.path.join(root, f))
                    except OSError:
                        pass

    def _publishing(self, d, on):
        p = os.path.join(d, self.PUBLISHING)
        if on:
            with open(p, "w"):
                pass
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
                self._rebase(part, base)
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
                self._apply(d, path, int(seq), base)
            size = os.path.getsize(os.path.join(d, "overlay.qcow2"))
            self._write_meta(d, {"gen": gen, "seq": int(seq), "at": self.now(), "bytes": size})
            self._publishing(d, False)
            return {"ok": True, "seq": int(seq)}

    def _rebase(self, part, base):
        """The agent's copy has the agent's backing path; on the master the backing is the image here (unsafe: no data read)."""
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

    def _apply(self, d, inc, seq, base=None):
        keep = os.path.join(d, f"inc-{seq}.qcow2")
        work = os.path.join(d, "overlay.qcow2.part")
        shutil.copyfile(os.path.join(d, "overlay.qcow2"), work)
        shutil.move(inc, keep)
        rc, out = self.run(["qemu-img", "rebase", "-u", "-b", work, "-F", "qcow2", keep])
        rebased = rc == 0                                               # never a commit of an increment still pointed at the
        if rebased:                                                     # agent's own image path (review 2 of 12-07, item 1)
            rc, out = self.run(["qemu-img", "commit", "-q", keep])      # the increment's clusters go into the copy
        if rebased and rc != 0 and base:                                # a copy pointed at its image in the wrong format (taken
            try:                                                        # before 12-07: a raw image as qcow2) is pointed again, once
                self._rebase(work, base)
                rc, out = self.run(["qemu-img", "commit", "-q", keep])
            except SyncError as e:
                rc, out = 1, str(e)
        if rc != 0:
            os.remove(work)
            os.remove(keep)
            raise SyncError(f"could not apply the increment: {out.strip()[-200:]}")
        self._publishing(d, True)
        os.replace(work, os.path.join(d, "overlay.qcow2"))
        old = sorted((f for f in os.listdir(d) if f.startswith("inc-")), key=lambda f: int(f[4:].split(".")[0]))
        for f in old[:-KEEP]:
            os.remove(os.path.join(d, f))

    def state(self, lab, node):
        base = self._dir(lab, node)
        out = {}
        try:
            names = os.listdir(base)
        except OSError:
            return out
        for disk in names:
            m = self._meta(os.path.join(base, disk))
            if m and os.path.exists(os.path.join(base, disk, "overlay.qcow2")) and not self._publishing_now(os.path.join(base, disk)):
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
        record's time (or, after a failed record write, until the next start drops it; final review 12-09, C26)."""
        d = self._dir(lab, node, disk)
        p = os.path.join(d, "overlay.qcow2")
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

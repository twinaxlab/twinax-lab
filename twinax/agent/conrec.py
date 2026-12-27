"""The console record: every device's console bytes from the first one, kept by boot (engine spec, section 5).

Record = the files of one device: <root>/<lab>/<node>/boot-<n>.log plus index.json. A boot is one run of the device from
start to stop; a live move continues the same boot on the new machine, a restart begins a new one. Bounds are data:
BOOT_MAX bytes per boot (the head and the tail are kept, the middle is dropped and said so), DEVICE_MAX bytes per device
(oldest boots removed first, never the current one). Readiness and anything else that asks "what did it print" read the
current boot only. Pure file logic here; the process that feeds it is conrecd.py.
"""
import json, logging, os, re, shutil, stat, threading, time
import ready as readymod

BOOT_MAX = 4 << 20            # bytes kept per boot
DEVICE_MAX = 16 << 20         # bytes kept per device, all boots together
HEAD_KEEP = 1 << 20           # of a boot that outgrows BOOT_MAX: this much of its start is never dropped (the boot messages)
RING = 256 << 10              # bytes of the current boot held in memory for live readers
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
GAP = b"\r\n[... console record: middle of this boot dropped (size bound) ...]\r\n"
# put before a moved device's earlier text whose first pages were lost on the way (the same text as native/console record.rs)
CUT_OFF = b"[... console record: the first part of this boot, recorded on another machine, was lost on its way here ...]\r\n"
def lost_mark(n):
    """The line put where bytes could not be written (the same text as native/console record.rs writes)."""
    return b"\r\n[... console record: %d bytes not recorded here (the record could not be written) ...]\r\n" % n


# On a boot's file: the id of the moved text put in front of it (the same as native/console record.rs). It goes on the new file
# before that file takes the old one's place, so a file that has it has the text, whatever was refused or killed half-way. A
# copy without it, or a file system that keeps none, only makes the text come twice if its "done" was lost: never go missing.
MOVED = "user.twinax.moved"


def _moved_in(path):
    """The id of the moved text in this boot file, b"" = none."""
    try:
        return os.getxattr(path, MOVED)
    except OSError:
        return b""


def _set_moved_in(f, mid):
    """The same for a new file (b"" = none: one left half-made by a kill may carry an id)."""
    try:
        if mid:
            os.setxattr(f.fileno(), MOVED, mid)
        else:
            os.removexattr(f.fileno(), MOVED)
    except OSError:
        pass


SAVE_AGAIN = 5.0              # an index that could not be written is tried again this often (native/console SAVE_AGAIN)


class Saver:
    """The records' index files written by a thread of their own, so no console and no request waits for the disk to take
    one (as native/console record.rs `save_later`): one copy of each file waits at most, the oldest file goes first, one the
    disk refuses is tried again every SAVE_AGAIN s. A record loaded meanwhile reads what waits (`pending`)."""

    def __init__(self):
        self.cv = threading.Condition()
        self.slots, self.busy, self.turn, self.failed = {}, None, 0, set()    # path -> [turn, not before, data, temp file]
        self.thread = None

    def put(self, path, data, tmp):
        with self.cv:
            self.turn += 1
            if path in self.slots:                     # newer bytes keep the place (and a refused one its wait)
                self.slots[path][2:] = [data, tmp]
            else:
                self.slots[path] = [self.turn, 0.0, data, tmp]
            if self.thread is None:
                self.thread = threading.Thread(target=self._loop, name="index-saver", daemon=True)
                self.thread.start()
            self.cv.notify_all()

    def pending(self, path):
        """What `path` will hold once the saver is done with it, or None: what is on disk is the newest."""
        with self.cv:
            if path in self.slots:
                return self.slots[path][2]
            return self.busy[1] if self.busy and self.busy[0] == path else None

    def forget(self, folder):
        """Nothing that waits under `folder` is written any more (it is about to be deleted: a save that still waited would
        make it again). -> False while one under it is being written: the caller asks again later, never waits here."""
        pre = os.path.join(folder, "")
        with self.cv:
            for p in [p for p in self.slots if p.startswith(pre)]:
                del self.slots[p]
            self.failed = {p for p in self.failed if not p.startswith(pre)}
            return not (self.busy and self.busy[0].startswith(pre))

    def flush(self, limit):
        """Before the recorder ends: what waits is written, for `limit` s at most (a file that fails is not waited for)."""
        end = time.monotonic() + limit
        with self.cv:
            for s in self.slots.values():
                s[1] = 0.0                             # tried once more now: the disk may take it again
            self.cv.notify_all()
            while (self.busy or any(s[1] == 0.0 for s in self.slots.values())) and time.monotonic() < end:
                self.cv.wait(max(0.0, end - time.monotonic()))

    def _loop(self):
        while True:
            with self.cv:
                now = time.monotonic()
                due = [(s[0], p) for p, s in self.slots.items() if s[1] <= now]
                if not due:
                    later = [s[1] for s in self.slots.values()]
                    self.cv.wait(min(later) - now if later else None)
                    continue
                path = min(due)[1]
                turn, _, data, tmp = self.slots.pop(path)
                self.busy = (path, data)
            why = None
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, path)                  # durable in the recorder (conrecd: durable.install)
            except OSError as e:
                why = e
                try:
                    os.unlink(tmp)                     # a half file never stays behind
                except OSError:
                    pass
            with self.cv:
                self.busy = None
                if why is None:
                    if path in self.failed:
                        self.failed.discard(path)
                        if not self.failed:
                            logging.info("the index of every console record is saved again")
                else:
                    if not self.failed:
                        logging.warning("the index of a console record could not be saved (%s: %s): tried again every %d s", path, why, SAVE_AGAIN)
                    self.failed.add(path)
                    again = time.monotonic() + SAVE_AGAIN
                    if path in self.slots:
                        self.slots[path][1] = again
                    else:
                        self.slots[path] = [turn, again, data, tmp]
                self.cv.notify_all()


SB_MAX = 1024                 # longest telnet subnegotiation taken as one: a lone IAC SB never swallows what follows it
                              # (the same bound as native/console wire.rs)


def strip_iac(data, state):
    """Remove telnet negotiation from a byte stream. `state` = [pending bytes] carried between chunks."""
    buf, out, i = state[0] + data, bytearray(), 0
    while i < len(buf):
        b = buf[i]
        if b != 255:
            out.append(b); i += 1
            continue
        if i + 1 >= len(buf):
            break
        c = buf[i + 1]
        if c == 255:
            out.append(255); i += 2
        elif c in (251, 252, 253, 254):
            if i + 2 >= len(buf):
                break
            i += 3
        elif c == 250:                                 # subnegotiation: up to IAC SE, if that comes within SB_MAX bytes
            end = buf.find(bytes([255, 240]), i + 2, i + 2 + SB_MAX + 2)
            if end >= 0:
                i = end + 2
            elif len(buf) >= i + 2 + SB_MAX + 2:       # too long to be one (a stray 0xff 0xfa): only the IAC SB goes
                i += 2
            else:
                break
        else:
            i += 2
    state[0] = bytes(buf[i:])
    return bytes(out)


class Record:
    def __init__(self, root, lab, node, boot_max=BOOT_MAX, device_max=DEVICE_MAX, head_keep=HEAD_KEEP, clock=time.time, saver=None):
        if not NAME_OK.match(str(lab)):
            raise ValueError("bad lab id")
        self.dir = os.path.join(root, str(lab), str(int(node)))
        self.boot_max, self.device_max, self.head_keep, self.clock = boot_max, device_max, min(head_keep, boot_max // 2), clock
        self.lock = threading.RLock()     # clear() opens the new boot inside its own hold
        self.saver = saver            # a Saver: the index is written by its thread (the recorder); None: here, at once
        self.index = self._load()
        self.f, self.size, self.ring, self.dropped = None, 0, bytearray(), 0
        self.open_n = None            # the boot being written; its file may be shut for a while (it could not be written)
        self.lost, self.pending_lost = 0, 0
        self.ready_rx, self.matcher = None, None      # the type's readiness pattern (step 5c); looking for it in the current boot
        self.keep = True              # False: this lab's consoles are not recorded (audit CB-26, D14: a per-lab switch); the
                                      # console and its readiness work the same, nothing goes to disk

    # ---- index
    def _load(self):
        out = {"boots": []}                        # [{n, started, ended, bytes, dropped}]
        try:
            raw = self.saver.pending(os.path.join(self.dir, "index.json")) if self.saver else None
            if raw is None:
                with open(os.path.join(self.dir, "index.json"), "rb") as f:
                    raw = f.read()
            d = json.loads(raw)
            if isinstance(d.get("boots"), list):
                # only boots this code can read: an entry of another shape failed every attach of the device (L15-7)
                d["boots"] = [b for b in d["boots"] if isinstance(b, dict) and isinstance(b.get("n"), int)]
                out = d
        except (OSError, ValueError, AttributeError):
            pass
        self._newer_boots(out["boots"])
        return out

    def _newer_boots(self, boots):
        """Boot files newer than the index knows: the recorder was killed before the index of their start was written (its
        saver writes it a moment later), or the index is gone. Listed as they are, so what they hold is read, and their
        numbers are never given to a later boot, which would empty them (as native/console record.rs `newer_boots`)."""
        last = max((b["n"] for b in boots), default=0)
        more = []
        try:
            names = os.listdir(self.dir)
        except OSError:
            names = []
        for name in names:
            m = re.fullmatch(r"boot-([0-9]+)\.log", name)
            if not m or int(m.group(1)) <= last:
                continue
            try:
                st = os.lstat(os.path.join(self.dir, name))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                more.append((int(m.group(1)), st.st_size, st.st_mtime))
        for n, size, at in sorted(more):
            if boots and boots[-1].get("ended") is None:
                boots[-1]["ended"] = at
            boots.append({"n": n, "started": at, "ended": None, "bytes": size, "dropped": 0})

    def _save(self):
        if self.saver is not None:                 # the recorder: written by the saver's thread, a console never waits for it
            self.saver.put(os.path.join(self.dir, "index.json"), json.dumps(self.index).encode(), os.path.join(self.dir, ".index.tmp"))
            return
        os.makedirs(self.dir, exist_ok=True)
        tmp = os.path.join(self.dir, ".index.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.index, f)
        os.replace(tmp, os.path.join(self.dir, "index.json"))

    def _path(self, n):
        return os.path.join(self.dir, f"boot-{int(n)}.log")

    def boots(self):
        with self.lock:
            return [dict(b) for b in self.index["boots"]]

    def current(self):
        """The boot being written (or the last one), or None when the device never started."""
        b = self.index["boots"]
        return b[-1]["n"] if b else None

    # ---- writing
    def new_boot(self):
        """The device starts: close the previous boot, open the next. -> its number."""
        with self.lock:
            self._close()
            if self.index["boots"] and self.index["boots"][-1].get("ended") is None:
                # the boot before was never ended (its recorder died, or it was replaced without a word): it ends now, with
                # what is on disk as its size
                b = self.index["boots"][-1]
                try:
                    on_disk = os.path.getsize(self._path(b["n"]))
                except OSError:
                    on_disk = 0
                dropped = b.get("dropped", 0)
                b["ended"], b["bytes"] = self.clock(), on_disk + dropped + b.get("lost", 0) - (len(GAP) if dropped else 0)
            n = (self.index["boots"][-1]["n"] + 1) if self.index["boots"] else 1
            try:
                os.unlink(self._late_path(n))          # a mark left by an earlier record of this number is not this boot's
            except OSError:
                pass
            self.index["boots"].append({"n": n, "started": self.clock(), "ended": None, "bytes": 0, "dropped": 0})
            self.size, self.ring, self.dropped, self.lost, self.pending_lost, self.open_n = 0, bytearray(), 0, 0, 0, n
            self.matcher = readymod.Matcher(self.ready_rx) if self.ready_rx else None      # readiness belongs to one boot
            try:
                os.makedirs(self.dir, exist_ok=True)
                self.f = open(self._path(n), "wb", buffering=0)
            except OSError:
                self.f = None                          # not writable now: the console goes on, the bytes are counted as lost
            self._trim_device()
            self._save()
            return n

    def resume(self):
        """Go on writing the current boot (the recorder restarted, or the device arrived by a live move). A device with no
        boot yet gets its first."""
        with self.lock:
            if self.open_n is not None:
                return self.index["boots"][-1]["n"]
            if not self.index["boots"]:
                pass
            else:
                b = self.index["boots"][-1]
                self.open_n, self.f, self.pending_lost = b["n"], None, 0
                self.dropped, self.lost, b["ended"] = b.get("dropped", 0), b.get("lost", 0), None
                if not b.get("late"):
                    try:
                        with open(self._late_path(b["n"])) as f:
                            b["late"] = f.read().strip() or None     # said before a restart, written beside the boot
                    except OSError:
                        pass
                if self._ensure() is None:
                    self.size = 0
                self.ring = bytearray(self._read_file(b["n"], max(0, self.size - RING), RING))
                self._save()
                return b["n"]
        return self.new_boot()

    # ---- readiness (engine step 5c): the same as native/console record.rs
    def set_ready(self, pattern):
        """The device's readiness pattern (its type's; None or "" = none). A recorder that was restarted finds it again in
        what the current boot has printed so far. -> the sentence for a pattern that cannot be used (the device is then
        recorded without readiness: "unknown", never "ready"), or None."""
        with self.lock:
            self.ready_rx, self.matcher = None, None
            if not pattern:
                return None
            try:
                m = readymod.Matcher(pattern)
            except ValueError as e:
                return str(e)
            self.ready_rx = pattern
            b = self.index["boots"][-1] if self.index["boots"] else None
            if self.open_n is not None and b is not None and b.get("ready") is None:
                if self.f:
                    self.f.flush()
                text = self._read_file(b["n"], 0, self.boot_max)
                if b.get("raw"):
                    text = strip_iac(text, [b""])
                if m.feed(text):
                    self._mark_ready(found=True)
                else:
                    self.matcher = m
            return None

    def _mark_ready(self, found=False):
        """The current boot said it is ready, now: seconds since the boot began, kept in the index (once per boot).
        `found`: seen in the file by a recorder that came back, not as it was printed: the moment is not known."""
        b = self.index["boots"][-1]
        b["ready"] = round(max(0.0, self.clock() - b["started"]), 3)
        if found and not b.get("late"):
            b["late"] = "found"
        self.matcher = None
        self._save()

    def _late_path(self, n):
        return os.path.join(self.dir, f"boot-{int(n)}.late")

    def late(self, why, defer=None):
        """From now on a readiness line seen in this boot is not a true time to ready (a measurement): something was
        typed into the device (a prompt can be its answer), or part of what it printed was not seen (the recorder came
        late or was away), so the first such line may be lost. The device still becomes ready when the line comes; only
        the time is not one. Said once; never taken back within the boot. Kept in memory (and in the index at its next
        save) and written beside the boot (`boot-<n>.late`): by `defer(fn)` when given (the recorder's loop never waits
        for the disk on a keystroke), else here."""
        with self.lock:
            b = self.index["boots"][-1] if self.open_n is not None and self.index["boots"] else None
            if b is None or b.get("ready") is not None or b.get("late"):
                return
            b["late"], path = why, self._late_path(b["n"])

        def write():
            try:
                with open(path, "w") as f:
                    f.write(why)
            except OSError:
                pass
        (defer or (lambda fn: fn()))(write)

    def ready(self):
        """Seconds from the current boot's start to its readiness line, or None (not seen yet, or the type has no pattern)."""
        with self.lock:
            return self.index["boots"][-1].get("ready") if self.open_n is not None and self.index["boots"] else None

    def ready_late(self):
        """Why the current boot's readiness time is not a true time to ready (`late`), or None: a true time, or not ready."""
        with self.lock:
            b = self.index["boots"][-1] if self.open_n is not None and self.index["boots"] else None
            return b.get("late") if b and b.get("ready") is not None else None

    def write(self, data):
        """Append console bytes to the current boot. Returns the boot's byte count so far (dropped bytes included)."""
        if not data:
            return self.total()
        with self.lock:
            if self.open_n is None:
                raise RuntimeError("no boot is open")
            if self.matcher is not None and self.matcher.feed(data):
                self._mark_ready()
            self.ring += data
            if len(self.ring) > RING:
                del self.ring[:len(self.ring) - RING]
            if not self.keep:
                b = self.index["boots"][-1]
                b["off"] = True                        # said in the record: from here on this boot was not recorded
                return b.get("bytes", 0)
            if self._ensure() is None:
                self._lose(len(data))
            else:
                self._put(data)
            if self.size > self.boot_max and self.f is not None:
                try:
                    self._trim_boot()
                except OSError:
                    self._shut()                       # tried again at the next write
            b = self.index["boots"][-1]
            b["bytes"], b["dropped"] = self._printed(), self.dropped
            if self.lost:
                b["lost"] = self.lost
            return b["bytes"]

    def _ensure(self):
        """The open boot's file at its end, with any loss said in it first; None when it cannot be written now (disk full,
        read-only, quota). The console never waits for it: what cannot be written is counted and said where it is missing."""
        if self.f is None:
            try:
                os.makedirs(self.dir, exist_ok=True)
                self.f = open(self._path(self.open_n), "ab", buffering=0)
                self.size = self.f.tell()
            except OSError:
                return None
        if self.pending_lost:
            mark = lost_mark(self.pending_lost)
            if self._put(mark, lose=False) < len(mark):
                return None
            self.pending_lost = 0
        return self.f

    def _put(self, data, lose=True):
        done = 0
        try:
            while done < len(data):
                n = self.f.write(data[done:])
                if not n:
                    raise OSError("short write")
                done += n
        except OSError:
            self.size += done
            self._shut()
            if lose:
                self._lose(len(data) - done)
            else:
                self._truncate_to(self.size - done)  # no half line
            return done
        self.size += done
        return done

    def _truncate_to(self, size):
        try:
            os.truncate(self._path(self.open_n), size)
            self.size = size
        except OSError:
            pass

    def _shut(self):
        if self.f is not None:                         # (a trim that fails has shut it already: never an error of its own)
            try:
                self.f.close()
            except OSError:
                pass
        self.f = None

    def _lose(self, n):
        self.lost += n
        self.pending_lost += n

    def _printed(self):
        return self.size + self.dropped + self.lost - (len(GAP) if self.dropped else 0)

    def prepend(self, data, cut=0, taken=lambda: None, mid=""):
        """Put earlier bytes of this same boot in front of what is recorded here: a device that arrived by a live move
        brings what it printed on the machine it came from, so its boot reads as one from the first byte. `cut`: bytes of
        that text already left out on the way (it was longer than a boot may be). `taken`: called once the text is in the
        file (what fails after that, a trim or the index, is no reason to bring it again). `mid`: the move's id, kept
        on the very file that has the text (MOVED; native/console record.rs does the same)."""
        if not data:
            taken()
            return self.total()
        with self.lock:
            if not self.index["boots"]:
                raise RuntimeError("no boot is open")
            n = self.index["boots"][-1]["n"]
            try:
                with open(self._path(n), "rb") as f:
                    have = f.read()
            except FileNotFoundError:                  # (any other fault is raised: never replaced by a file without it)
                have = b""
            # taken just before a restart lost its "done": not put in front twice, nor in a boot that began since
            if mid and any(_moved_in(self._path(b["n"])) == mid.encode() for b in self.index["boots"]):
                taken()
                return self.total()
            was_open = self.open_n is not None
            if self.f is not None:
                self._shut()
            self._replace(n, mid.encode(), data + have)
            taken()
            # the text is in: a full disk from here on costs the trim, never the count or the closed state
            self.open_n, self.size = n, len(data) + len(have)
            if not was_open:
                b = self.index["boots"][-1]
                self.dropped, self.lost = b.get("dropped", 0), b.get("lost", 0)
            try:
                if self.size > self.boot_max:
                    self._trim_boot()
            except OSError:
                pass
            self.dropped += cut
            b = self.index["boots"][-1]
            b["bytes"], b["dropped"] = self._printed(), self.dropped
            if self.lost:
                b["lost"] = self.lost
            self.ring = bytearray(self._read_file(n, max(0, self.size - RING), RING))
            if not was_open:
                self._shut()
                self.open_n = None
            self._save()
            return b["bytes"]

    def total(self):
        b = self.index["boots"]
        return b[-1]["bytes"] if b else 0

    def release(self):
        """Let go of the open boot's file without ending the boot (the daemon dropped this device's attachment): the next
        write opens it again. Before (12-04) the file stayed open until the garbage collector found the attachment."""
        with self.lock:
            self._shut()

    def end_boot(self):
        with self.lock:
            self._close()
            self._save()

    def _close(self):
        if self.open_n is not None:
            if self.f is not None:
                self._shut()
            self.open_n = None
            b = self.index["boots"][-1]
            b["ended"], b["bytes"], b["dropped"] = self.clock(), self._printed(), self.dropped
            if self.lost:
                b["lost"] = self.lost

    def _replace(self, n, mid, data):
        """Boot `n`'s file made anew, whole or not at all (nothing half-made stays on a full disk)."""
        tmp = self._path(n) + ".tmp"
        try:
            with open(tmp, "wb") as f:
                _set_moved_in(f, mid)
                f.write(data)
            os.replace(tmp, self._path(n))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _trim_boot(self):
        """Keep the boot's head (its boot messages) and its newest bytes; the middle goes, with one marker saying so."""
        n = self.index["boots"][-1]["n"]
        self._shut()
        skip = self.head_keep + (len(GAP) if self.dropped else 0)       # an earlier trim left the marker right after the head
        with open(self._path(n), "rb") as f:
            head = f.read(self.head_keep)
            f.seek(max(skip, self.size - self.boot_max // 2))
            start = f.tell()
            tail = f.read()
        self._replace(n, _moved_in(self._path(n)), head + GAP + tail)      # what the old file had in front, the new one has too
        self.dropped += start - skip
        self.f = open(self._path(n), "ab", buffering=0)
        self.size = self.f.tell()

    def _trim_device(self):
        """Oldest boots go first until the device is within its bound; the current boot is never removed."""
        boots = self.index["boots"]
        def on_disk(b):
            try:
                return os.path.getsize(self._path(b["n"]))
            except OSError:
                return 0
        while len(boots) > 1 and sum(on_disk(b) for b in boots) + self.boot_max > self.device_max:
            old = boots.pop(0)
            for f in (self._path(old["n"]), self._path(old["n"])[:-4] + ".late"):
                try:
                    os.unlink(f)
                except OSError:
                    pass

    # ---- reading
    def _read_file(self, n, offset, limit):
        try:
            with open(self._path(n), "rb") as f:
                f.seek(max(0, int(offset)))
                return f.read(int(limit))
        except OSError:
            return b""

    def read(self, boot=None, offset=0, limit=1 << 20):
        """Bytes of one boot from a file offset. -> {"boot", "offset", "next", "data", "boots"}; boot None = the current one."""
        with self.lock:
            if self.f:
                self.f.flush()
            n = self.current() if boot is None else int(boot)
            known = [b["n"] for b in self.index["boots"]]
            if n not in known:
                return {"boot": n, "offset": 0, "next": 0, "data": b"", "boots": known}
            data = self._read_file(n, offset, min(int(limit), 4 << 20))
            if any(b["n"] == n and b.get("raw") for b in self.index["boots"]):
                # written by the native recorder as it came off a telnet console: its option bytes are not console text.
                # A sequence cut by the end of this page is left for the next one.
                held = [b""]
                text = strip_iac(data, held)
                return {"boot": n, "offset": max(0, int(offset)), "next": max(0, int(offset)) + len(data) - len(held[0]), "data": text, "boots": known}
            return {"boot": n, "offset": max(0, int(offset)), "next": max(0, int(offset)) + len(data), "data": data, "boots": known}

    def tail(self, n=RING):
        """The newest bytes of the current boot, from memory (what a console that opens now is shown first)."""
        with self.lock:
            return bytes(self.ring[-n:])

    def first_line(self, boot=None):
        """The first non-empty line a boot printed (the proof that nothing before it was lost)."""
        d = self.read(boot, 0, 4096)["data"]
        for line in d.replace(b"\r", b"").split(b"\n"):
            if line.strip():
                return line.decode("utf-8", "replace")
        return ""

    def clear(self):
        """The user deleted this device's record while it runs (audit CB-26; review 6 round 2, item 2): every stored boot
        goes, and recording goes on in a fresh first boot that keeps the running boot's start, readiness and telnet mode
        (the console itself is never touched). -> the new boot's number."""
        with self.lock:
            old = dict(self.index["boots"][-1]) if self.index["boots"] else {}
            was_open = self.open_n is not None
            self._close()
            if self.saver is not None:                 # (the recorder waited first until none under it was being written)
                self.saver.forget(self.dir)
            shutil.rmtree(self.dir, ignore_errors=True)
            self.index = {"boots": []}
            if not was_open:
                return None
            n = self.new_boot()
            b = self.index["boots"][-1]
            for k in ("started", "ready", "late", "raw"):
                if old.get(k) is not None:
                    b[k] = old[k]
            if old.get("ready") is not None:
                self.matcher = None                     # already ready: never "ready" again in this boot
            b["cleared"] = self.clock()
            self._save()
            return n

    def remove(self):
        """The device was wiped or deleted: its record goes with it."""
        with self.lock:
            self._close()
            if self.saver is not None:                 # (the recorder waited first until none under it was being written)
                self.saver.forget(self.dir)
            shutil.rmtree(self.dir, ignore_errors=True)
            self.index = {"boots": []}

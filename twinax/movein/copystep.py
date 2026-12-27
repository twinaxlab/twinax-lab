"""The move-in's copy step (audit 12-08, M2): what a backup does not carry, from an EVE-NG or PNETLab server's disk (mounted
read-only) or an extracted backup, into twinax's own places. Nothing is ever written to the source.

    python3 -m movein.copystep /mnt/old-disk        the list: what would be copied where, what would be kept, what not
    python3 -m movein.copystep /mnt/old-disk --do   copy it (run again at the cut-over: the top-up copies what changed)

- Labs (`labs/**.unl`, each made twinax's own `.yaml`, and the files beside them): under twinax's lab folder at the same place. A server's disk has no
  twinax backup to bring them (PNETLab proof 12-11: the device states came, their lab did not).
- Images and the IOL licence: under twinax's image folder, by their place under EVE's (`addons/qemu/<image>/<file>` ->
  `<images>/qemu/<image>/<file>`).
- Device disks (QEMU overlays, IOL and Dynamips NVRAM and flash, VLAN databases): into the folder the server's own agent
  runs that device from (`<agent>/labs/<lab id>/<node>/`, the same file names: IOL and Dynamips name them by the node
  number, as EVE does), then each overlay is pointed at its image's new place (imagepaths.rebase_overlays, per device, so
  one missing image stops only its own device). One running copy per lab in twinax: of several users' copies of a device,
  the one written last is used; the others are kept under <data>/movein/other-pods/ and named in the report.
- Containers EVE made: their writable layer becomes the device's own layer (`upper/`).
- Container images: into twinax's image store, every one the old server's labs could use. Not those of the server's own
  services (a repository that runs a container which is no lab's device, and no lab uses): named in the report. Docker's
  older store keeps no copy of an image as a registry gives it: those are named too, to be got again by their name.
- The old Clouds' networks (pnet1..8 and the card each sat on) are fixed in the table the master reads
  (data/engine/clouds.json, hostnets.legacy_table): by the network's address, else by the card's name when this machine
  has that card (EVE lists eth1..eth8 whether or not they exist); else the Cloud stays private and the report says so (M80).

Every file is verified by its sha256 as it is copied. A file already here is never overwritten unless it is still exactly
what an earlier run of this copy wrote (the top-up); else the source's copy is put under <data>/movein/kept/ and named.
A file a running device holds open is left and named. GNS3 projects are not read here: their lab import brings them."""
import contextlib, fcntl, hashlib, io, ipaddress, json, os, re, shutil, stat, subprocess, sys, tarfile, time, uuid, zlib
import durable                  # its renames reach the disk whole, also run on its own (LF-12)

import labpath, labstore
from .common import LINK_REASON, Item, Source, platform_role, scan

ADDONS = "/opt/unetlab/addons"                # where EVE's images are, and what the disks' headers name
IMAGE_TOPS = (ADDONS, "/addons")              # the same folder on a server's disk, and in an extracted backup
LAB_TOPS = ("/opt/unetlab/labs", "/labs")
OLD_LAB_ROOT = "/opt/unetlab/labs"          # where this server kept its own labs before Part 8 step 3 (copied.json's keys)
NEWER = "/var/lib/twinax"                   # where a later twinax on the old server kept labs, images, data and backups
ROOM_SPARE = 2 << 30                         # kept free on each disk the copy writes to (the server's own writes)


class ChangedHere(OSError):
    """The place a copy was going to was written here meanwhile: its fate is decided again."""


class NoRoom(Exception):
    """A disk cannot take the copy: nothing was written."""


BACKUP_NAME = re.compile(r"(twinax|eve)-backup-[0-9]{8}-[0-9]{6}(-[a-z0-9-]+)?\.tar\.gz")   # backup.NAME_OK: what Backups lists
# where a link or an unread folder hides labs, device disks or images (E3-05): the run ends in error until it is looked at
# (a server's disk; an extracted backup's own folders)
READ_TOPS = {True: ("/opt/unetlab/labs", ADDONS, "/opt/unetlab/tmp", "/var/lib/twinax-agent"),
             False: ("/labs", "/addons", "/tmp", "/data", "/twinax-data")}
# and the folders whose own link (or one above them) hides all they hold: what is inside these is not the owner's to place
ROOTS = ("/var/lib/docker", "/var/lib/docker/overlay2", "/var/lib/docker/containers", "/var/lib/docker/image", "/var/lib/containerd",
         "/var/lib/twinax-console", "/var/lib/mysql", "/var/lib/mysql/eve_ng_db", "/var/lib/mysql/pnetlab_db")
# where an earlier twinax kept its rights file, and what says it was there at all (a server's disk; an extracted backup)
RIGHTS = {True: (("/var/lib/twinax/data",), ("/var/lib/twinax",)),
          False: (("/twinax-data", "/data"), ("/twinax-data",))}
CHUNK = 1 << 20


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


PART = ".twinax.part"              # a copy still being made. Never plain .part: the old server may have a file called so


def _write(src, path, dest, want=None, placing=lambda digest: None, data=None):
    """Copy one source file (or `data`, what was made of it) to `dest` through a PART file, holes kept (a Dynamips flash is mostly holes) -> its sha256.
    A file that does not hash as the list said (changed since it was read) is not put in place. `placing` hears its hash
    just before it takes its place."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part, h = dest + PART, hashlib.sha256()
    try:
        with (src.open(path) if data is None else io.BytesIO(data)) as r, open(part, "wb") as w:
            for b in iter(lambda: r.read(CHUNK), b""):
                h.update(b)
                if b.count(0) == len(b):
                    w.seek(len(b), 1)
                else:
                    w.write(b)
            w.truncate()
            w.flush()
            os.fsync(w.fileno())
        got = h.hexdigest()
        if want and got != want:
            raise OSError(f"it changed on the source while it was copied (run the copy again)")
        os.chmod(part, src.stat(path).st_mode & 0o777)              # no setuid/setgid/sticky: a lab's files run as no one special
        placing(got)
        os.replace(part, dest)
        return got
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise


def _tree_sig(path, ctime=True):
    """What a folder holds, by name, size, mode and times: an earlier copy left untouched still has the same one. The
    change time too: a chmod/chown, or a same-size write in the copy's second, passed as "unchanged" (12-09, C1)."""
    h = hashlib.sha256()
    for d, dirs, files in os.walk(path):
        dirs.sort()
        for f in sorted(files):
            try:
                st = os.lstat(os.path.join(d, f))
            except OSError:
                continue
            h.update(f"{os.path.relpath(os.path.join(d, f), path)}\0{st.st_size}\0{st.st_mode}\0{st.st_mtime_ns}\0"
                     f"{st.st_ctime_ns if ctime else ''}\n".encode("utf-8", "surrogateescape"))
    return h.hexdigest()


def _layer_marks(path):
    """The rest of what a container's layer says: deleted-file marks (device nodes), links, modes, folder marks (their
    attributes). A layer where something was only deleted has the same files as before, and never came."""
    h = hashlib.sha256()
    for d, dirs, files in os.walk(path):
        dirs.sort()
        for f in ["", *sorted(dirs + files)]:
            p = os.path.join(d, f) if f else d
            try:
                st = os.lstat(p)
                to = os.readlink(p) if stat.S_ISLNK(st.st_mode) else ""
                marks = sorted((a, os.getxattr(p, a, follow_symlinks=False).hex()) for a in os.listxattr(p, follow_symlinks=False)
                               if "overlay." in a)
                mode, dev = st.st_mode, st.st_rdev
            except OSError:
                mode, dev, to, marks = 0, 0, "?", []
            h.update(f"{os.path.relpath(p, path)}\0{mode}\0{dev}\0{to}\0{marks}\n".encode("utf-8", "surrogateescape"))
    return h.hexdigest()


def upper_in_use(path, mountinfo="/proc/self/mountinfo"):
    """True when a mounted container uses this folder as its writable layer (the agent mounts it in this namespace)."""
    want = "upperdir=" + os.path.realpath(path)
    try:
        with open(mountinfo) as f:
            return any(want + "," in line or line.rstrip().endswith(want) for line in f)
    except OSError:
        return True                                          # cannot tell: never replaced under a running device


def _past_header(path):
    """The hash of a qcow2 file after its first cluster, the only part a new backing name changes (qemu-img rebase -u);
    None for another file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        head = f.read(24)
        if head[:4] != b"QFI\xfb":
            return None
        f.seek(1 << min(21, max(9, int.from_bytes(head[20:24], "big"))))
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def _ok_name(s):
    return bool(s) and all(c.isalnum() or c in "._+-" for c in s) and not s.startswith(".")


class Copier:
    def __init__(self, src, plan, images, agent_labs, data, held=None, rebase=None, card_here=None, oci=None, host=None, lab_root=None,
                 import_users=None, console=None, backups=None, accept_unread=False):
        import imagepaths, registry, socket
        # twinax's backup folder beside its data folder (backup.DIR: /var/lib/twinax/{data,backups})
        self.backups = (backups or os.path.join(os.path.dirname(os.path.realpath(data)), "backups")).rstrip("/")
        self.rights_hidden = None                     # the folder of an earlier twinax's data that is not here (old_rights)
        self.accept_unread = accept_unread            # --accept-unread: the owner knows what could not be read
        self.import_users = import_users              # accounts.import_users on the twinax master; None: a test's own copy
        self.oci, self.host = oci or os.path.join(data, "engine", "oci"), host or socket.gethostname()
        self.registry = registry
        self.src, self.plan, self.data = src, plan, data
        self.lab_root = lab_root.rstrip("/") or "/" if lab_root else None   # None: the labs are not this copy's (a test's own)
        self.images, self.labs = images.rstrip("/") or "/", agent_labs.rstrip("/") or "/"   # one spelling for the prefix tests
        self.card_here = card_here or (lambda c: os.path.exists(os.path.join("/sys/class/net", c)))
        self.held = held or imagepaths.held_open
        self.rebase = rebase or imagepaths.rebase_overlays
        self.ledger_path = os.path.join(data, "movein", "copied.json")
        try:
            with open(self.ledger_path) as f:
                self.ledger = json.load(f)
        except (OSError, ValueError):
            self.ledger = {}
        self.ledger = {k: v for k, v in self.ledger.items() if isinstance(v, dict)} if isinstance(self.ledger, dict) else {}
        # what a cut run wrote before its ledger: each copy is journaled as started, then done (audit 12-13, E3-03: a
        # run killed after its files left them unrecorded, and every later top-up set the newer source copy aside)
        self.journal_path = self.ledger_path + ".journal"
        try:
            with open(self.journal_path) as f:
                for line in f:
                    try:
                        j = json.loads(line)
                        self.ledger[j.pop("to")] = j
                    except (ValueError, KeyError, TypeError, AttributeError):
                        pass                                 # its last line, cut mid-write
        except OSError:
            pass
        for e in self.ledger.values():
            if not isinstance(e.get("was", {}), dict):       # (a hand-edited or damaged ledger: read as no entry before it)
                e["was"] = None
        # copies recorded while twinax kept its labs in an older folder (Part 8 step 3) are found by their new path
        for old, new in ((OLD_LAB_ROOT, self.lab_root),):
            if new and new != old:
                for k in [k for k in self.ledger if k.startswith(old + "/")]:
                    self.ledger.setdefault(new + k[len(old):], self.ledger.pop(k))
        self.rows, self.clouds, self.rebased, self.notes, self.parked = [], {}, [], [], []
        self.seen = {}                                # what decide() found at each place: its hash
        self.ids = {}                                 # destination -> the id its lab gets ("": it cannot be given one of its own)
        self.made = {}                                # destination -> a lab's file in twinax's format (_as_yaml)
        self.stats = {}                               # and the file itself (_stat_of), looked at again before it is replaced
        self.console = console or "/var/lib/twinax-console"   # the host agent's console records (agent/conrecd.ROOT)
        self.restored = None                          # what the old server's backups restored here put in the labs (_restored_lab)

    def _as_yaml(self, it, new_id=None):
        """The lab file of `it` as twinax keeps it: the same bytes at every run for the same file, so a later top-up knows
        its own copy. None when not all of it would be carried. `new_id`: the id it gets, its virtual machines' ids with it."""
        try:
            raw = self.src.read_bytes(it.path)
            if it.sha256 and hashlib.sha256(raw).hexdigest() != it.sha256:
                return None                                  # changed since the list was made: the plain copy says so
            lab = labstore.parse(raw, it.path)
            if new_id:
                lab.tree.getroot().set("id", new_id)
                for n in lab.tree.iter("node"):
                    if n.get("uuid"):
                        n.set("uuid", str(uuid.uuid5(uuid.UUID(new_id), n.get("uuid"))))
            text = lab.to_yaml()
            return None if labstore.lost_between(lab.tree, labstore.parse(text.encode()).tree) else text.encode()
        except (OSError, ValueError, RecursionError):
            return None

    # ---------------------------------------------------------------- what goes where
    def jobs(self):
        """[(item, destination, "file" | "tree")], the other pods' copies included (to their own folder)."""
        out, disks, first = [], {}, {}
        for it in self.plan.images + self.plan.licences:
            top = next((t for t in IMAGE_TOPS if (it.path or "").startswith(t + "/")), None)
            if top:
                out.append((it, os.path.join(self.images, os.path.relpath(it.path, top)), "file"))
            else:
                self.notes.append(f"{it.path or it.name}: not under the old server's image folder; not copied")
        for it in self.plan.labs if self.lab_root else ():
            if it.kind not in ("lab", "unreadable-lab", "attachment"):
                continue                                     # a picture is inside its lab's file
            top = next((t for t in LAB_TOPS if (it.path or "").startswith(t + "/")), None)
            dest = os.path.normpath(os.path.join(self.lab_root, os.path.relpath(it.path, top))) if top else None
            if dest and dest.startswith(self.lab_root + "/"):
                lid = str((it.info or {}).get("id") or "").lower() if it.kind == "lab" else ""
                # two files of one lab id on the old server: one lab here runs on that id, the second gets its own, the same
                # at every run (final audit, Duet E-201: both ran the same devices, and one file's could be wiped)
                new_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{lid}/{os.path.relpath(dest, self.lab_root)}")) if lid in first else None
                if it.kind == "lab" and dest.endswith(labpath.OLD):        # placed in twinax's own format; one that does not
                    made = self._as_yaml(it, new_id)                        # carry whole goes as it is, and is named there
                    if made is not None:
                        dest = labpath.address(dest)
                        self.made[dest] = made
                if new_id:
                    done = dest in self.made
                    self.ids[dest] = new_id if done else ""
                    self.notes.append(f"{it.path}: the old server gave it the id of {first[lid]}: " + (
                        "it comes as a lab of its own, whose devices start new (their saved disks go with the other one)"
                        if done else "it could not be given one of its own and is kept aside"))
                elif lid:
                    first[lid], self.ids[dest] = it.path, lid
                out.append((it, dest, "file"))
            else:
                self.notes.append(f"{it.path or it.name}: not under the old server's lab folder; not copied")
        for it in self.plan.console_records:                 # the old builder's console records (E3-12)
            rel = self._rel(it)
            if rel:
                out.append((it, os.path.join(self.console, rel), "file"))
        # what an earlier twinax kept that no backup carries (its packet captures, its off-server copy's key: backup.
        # never_packed), and its backups themselves, into Backups to restore the rest from (audit 12-13, E3-02)
        for it in self.plan.captures:
            rel = os.path.normpath(str(it.info.get("rel") or os.path.basename(it.path or "")))
            if rel not in (".", "") and not rel.startswith(("../", "/")) and rel != "..":
                out.append((it, os.path.join(self.data, "captures", rel), "file"))
            else:
                self.notes.append(f"{it.path}: not a capture's place under its folder; not copied")
        for it in self.plan.owner_files:
            name = os.path.basename(it.path or "")
            if it.kind == "backup" and BACKUP_NAME.fullmatch(name):
                out.append((it, os.path.join(self.backups, name), "file"))
            elif it.kind == "offsite-key":
                out.append((it, os.path.join(self.data, "offsite", name), "file"))
        # a VPCS device's saved settings live only in startup.vpc (no NVRAM): carried with its disks (agy 1). EVE's other
        # generated configs are not: a file in the device's folder means "booted before" and its day-0 would be skipped
        vpc = [it for it in self.plan.configs if it.kind == "node-config" and os.path.basename(it.path or "") == "startup.vpc"]
        for it in self.plan.device_disks + vpc:
            i = it.info
            rel = self._rel(it)
            if _ok_name(str(i.get("lab_id"))) and isinstance(i.get("node"), int) and rel:
                disks.setdefault((i["lab_id"], i["node"]), {}).setdefault(self._run_of(i), []).append(
                    (it, rel, "tree" if it.kind == "layer" else "file"))    # the old builder's container layer: whole (E3-12)
            else:
                self.notes.append(f"{it.path}: not a device disk of a known lab and node; not copied")
        for it in self.plan.containers:
            i = it.info
            if it.kind == "image" and i.get("store") == "containerd":
                continue                                     # container_images()
            if it.kind == "image":
                self.notes.append(f"container image {it.name}: not copied (this Docker keeps no copy to take): get it again by its "
                                  "name in Images before starting a device that uses it; one built on the old server is on no registry: "
                                  "`docker save` it there, then `python3 /opt/twinax/registry.py load -i <file>` here")
            elif it.kind == "container" and i.get("writable_layer") and _ok_name(str(i.get("lab_id"))) and isinstance(i.get("node"), int):
                disks.setdefault((i["lab_id"], i["node"]), {}).setdefault(self._run_of(i), []).append((it, "upper", "tree"))
            elif it.kind == "container":
                self.notes.append(f"container {it.name}: not a device of a lab (or no writable layer); not copied")
        # a lab several users ran (each in their own pod, or PNETLab session): ONE run becomes the lab whole, the newest,
        # never a device-by-device mix no user ever had (audit 12-13, E3-04); the others are kept aside (and named), their
        # containers' layers included (agy 3). The old server's own builder ("twinax": one folder per lab, no pod) goes
        # with it device by device, the newer of the two where both hold one.
        by_lab = {}
        for (lab, node), runs in disks.items():
            by_lab.setdefault(lab, {})[node] = runs
        age = lambda items: max(self._age(it, kind) for it, _, kind in items)
        for lab, nodes in sorted(by_lab.items()):
            pods = sorted({r for runs in nodes.values() for r in runs if r != "twinax"})
            lab_run = max(pods, key=lambda r: age([x for runs in nodes.values() for x in runs.get(r, [])])) if pods else None
            if len(pods) > 1:
                who = lambda r: next((f"{it.info['user']}'s ({r})" for runs in nodes.values() for it, _, _ in runs.get(r, [])
                                      if it.info.get("user")), r)
                self.parked.append(lab)
                self.notes.append(f"lab {lab}: the copy of {who(lab_run)} became the lab; the copies of "
                                  f"{', '.join(who(r) for r in pods if r != lab_run)} are kept aside under "
                                  f"{os.path.join(self.data, 'movein', 'other-pods')}")
            for node, runs in sorted(nodes.items()):
                cand = [r for r in (lab_run, "twinax") if r in runs]
                newest = max(cand, key=lambda r: age(runs[r])) if cand else None
                self._each_run(lab, node, runs, newest, out)
        return out

    def _each_run(self, lab, node, runs, newest, out):
        """One device's files of every run: the chosen run's to the agent's lab folder, the others' kept aside."""
        for run, items in sorted(runs.items(), key=lambda x: str(x[0])):
            for it, rel, kind in items:
                if run == newest:
                    out.append((it, os.path.join(self.labs, lab, str(node), rel), kind))
                else:
                    out.append((it, os.path.join(self.data, "movein", "other-pods", run, lab, str(node), rel), kind))

    @staticmethod
    def _run_of(i):
        """The pod (EVE) or pod and lab session (PNETLab) a device's files came from: one folder name; "twinax" for the old
        server's own builder (E3-12)."""
        if i.get("run"):
            return str(i["run"])
        return f"pod{i.get('pod')}" + (f"-session{i['lab_session']}" if i.get("lab_session") is not None else "")

    @staticmethod
    def _rel(it):
        """The file's place inside its node folder, never an absolute or escaping path: PNETLab's folders are
        tmp/<lab session>/<node session>/, not EVE's tmp/<pod>/<lab>/<node>/ (agy 2: its disks were written to
        the old platform's own path on this machine)."""
        i, path = it.info, it.path or ""
        folder = i.get("folder")
        if folder:
            rel = os.path.relpath(path, folder)
        else:
            cut = f"/{i.get('pod')}/{i.get('lab_id')}/{i.get('node')}/"
            rel = path.split(cut, 1)[1] if cut in path else os.path.basename(path)
        if not rel or os.path.isabs(rel) or rel.split(os.sep)[0] == "..":
            return None
        # PNETLab gives an IOL device its own number (node_sessions.node_session_iol) and names its NVRAM and VLAN files by
        # it; twinax (as EVE) names them by the node: R1, node 2, IOL 1 started blank from nvram_00001 (PNETLab proof 12-11)
        iol, node = i.get("iol_id"), i.get("node")
        if isinstance(iol, int) and isinstance(node, int) and iol != node:
            for name in ("nvram_%05d", "vlan.dat-%05d"):
                if os.path.basename(rel) == name % iol:
                    return os.path.join(os.path.dirname(rel), name % node)
        return rel

    def _age(self, it, kind):
        if kind != "tree":
            return self._mtime(it.path)
        layer = it.info["writable_layer"]
        try:                                             # a layer's newest file, not its folder's own time
            return max([self._mtime(layer)] + [self._mtime(f) for f in self.src.walk(layer)])
        except OSError:
            return self._mtime(layer)

    def _mtime(self, path):
        try:
            return self.src.stat(path).st_mtime
        except OSError:
            return 0

    def _repo(self, name):
        try:
            p = self.registry.parse(name)
            return p["host"], p["repo"], p["name"]
        except self.registry.RegistryError:
            return None, None, name

    def container_images(self, do, say):
        """The images of Docker's containerd store into twinax's own, by the store's own pull (each file checked)."""
        rows = [it for it in self.plan.containers if it.kind == "image" and it.info.get("store") == "containerd"]
        services = {self._repo(c.info.get("image"))[:2] for c in self.plan.containers if c.kind == "container" and not c.info.get("lab_id")}
        used = {self._repo(n)[2] for n in self.plan.lab_images}
        for it in rows:
            host, repo, name = self._repo(it.name)
            digest, key = it.info["image_id"], "container image " + name
            if not host:
                self.notes.append(f"{key}: not copied: twinax cannot use that name; give it another on the old server (`docker tag`)")
                continue
            if name not in used and (host, repo) in services:
                self.notes.append(f"{key}: not copied: a service of the old server runs it, and no lab uses it")
                continue
            store = self.registry.Store(self.oci, http=self.plan.engine.http(digest))
            row = {"what": key, "to": self.oci, "size": 0, "action": "copy"}
            try:
                here = (store.inspect(name) or {}).get("Id")
                m = store._manifest(self.registry.Client(host, repo, store.http), digest, name)[2]
                row["size"] = sum(int(l.get("size") or 0) for l in m["layers"])
                gone = [l["digest"] for l in m["layers"] + [m["config"]] if not self.src.isfile(self.plan.engine.blob(l["digest"]) or "")]
                if here == digest:
                    row["action"] = "same"
                elif here and (self.ledger.get(key) or {}).get("here") != here:
                    row["action"] = "same"                   # this server's own image under that name stays
                    self.notes.append(f"{key}: this server has its own image under that name; the old server's was not brought")
                elif gone:
                    raise self.registry.RegistryError("the old server does not hold all of its files: get it again by its name in Images")
                elif do:
                    self._room_for([(Item("image", name, size=row["size"]), os.path.join(self.oci, "x"))])   # E3-N8
                    store.pull(it.name)
                    self._note(key, {"source": digest, "here": digest})
                    row["done"] = True
            except (self.registry.RegistryError, NoRoom, OSError, KeyError, TypeError, ValueError, AttributeError) as e:
                row.update(action="failed", why=str(e))
            if do and row["action"] != "same":
                say(f"{row['action']:6} {key}" + (f": {row['why']}" if row.get("why") else ""))
            self.rows.append(row)

    def account_rows(self):
        """The old accounts as accounts.import_users takes them (backup.old_rows' shape), each with its pod."""
        pods = {i.info.get("username"): i.info for i in self.plan.pods if i.kind == "pod"}
        rows = []
        for it in self.plan.accounts:
            if it.kind != "account":
                continue
            i, s = it.info, it.secret or {}
            p = pods.get(i.get("username")) or {}
            rows.append({"username": i.get("username"), "password": s.get("password"), "email": i.get("email"),
                         "name": i.get("name"), "expiration": i.get("expiration"), "folder": i.get("folder"),
                         "html5": i.get("html5"), "cookie": s.get("cookie"), "session": s.get("session"), "ip": s.get("ip"),
                         "pod": i["pod"] if i.get("pod") is not None else p.get("pod"),
                         "pexpiration": p.get("expiration"), "lab": p.get("lab_id"), "hash_kind": i.get("hash_kind"),
                         "active": i.get("active", True), "role": i.get("role")})
        return rows

    def old_rights(self, names):
        """{account: its entry} of `names` from an earlier twinax install's policy.json on the old disk, read from its own
        place, never through the list of what was found (a part of it that stopped half-way made everyone an
        administrator). {} when twinax was never on that server, or its data folder holds no such file (an early one, whose
        accounts were all administrators). That folder is missing or empty (a disk not mounted), or the file cannot be
        read: None (nobody comes), or everyone a "user" once the owner accepts what could not be read: never more than
        they had.
        Once every account had been given its entry (entries_written), one without an entry was a "user" (Duet's round 3,
        E3-N2). An entry is found by its exact name, as that server did; by the only one that differs in case, it never
        gives more than that rule; of several, none can be told: "user" (E3-N3)."""
        disk = self.src.isdir("/opt/unetlab")
        places, signs = RIGHTS[disk]
        there = lambda p: self.src.exists(p) or self.src.islink(p)
        # the newer folder first, but one with no rights file beside an older one that has it was never run on: an install
        # that finds data in both moves nothing and leaves the older release running (readers 12-15, M2)
        found = [p for p in places if there(p)]
        place = next((p for p in found if there(p + "/policy.json")), found[0] if found else None)
        # but one on a disk that is not mounted here was not looked at: an older file never speaks for it (readers 12-15, R3),
        # and with no file in those that are here, any of the others may hold it
        asked = places[:places.index(place)] if place and there(place + "/policy.json") else places
        self.rights_hidden = next((h for p in asked for h in [self.src.hidden_by(p)] if h), None)
        if self.rights_hidden:
            return {n: {"role": "user"} for n in names} if self.accept_unread else None
        path = f"{place}/policy.json"
        # twinax's own backup, unpacked without its data folder: the file was there
        bare = not disk and there("/backup.json") and not there("/twinax-data")
        if not there(path) and not bare and (all(self.src.listdir(p) for p in found) if found else not any(there(s) for s in signs)):
            return {}
        d = self.src.read_json(path, default=None)
        users = d.get("users", {}) if isinstance(d, dict) else None
        if not isinstance(users, dict):
            return {n: {"role": "user"} for n in names} if self.accept_unread else None
        out = {}
        for n in names:
            alike = [k for k in users if str(k).casefold() == n.casefold()]
            e = users.get(n, users[alike[0]] if len(alike) == 1 else None)
            if e and n not in users and d.get("entries_written") and not (isinstance(e, dict) and e.get("role") == "user"):
                e = None
            if e:
                out[n] = e if isinstance(e, dict) else {"role": "user"}
            elif len(alike) > 1 or d.get("entries_written"):
                out[n] = {"role": "user"}
        return out

    def accounts(self, do, say):
        """The old server's accounts into twinax's own store (an account already here stays as it is). Each comes with
        the rights an earlier twinax install there gave it (old_rights), else with the role it had there (EVE's own accounts
        were all administrators; another role never becomes one: policy.platform_role): an account switched off there does not come (review 12-11 item 1: it signed in
        here with full rights), and one whose old role was not an administrator's is named. A password kept in a form
        twinax cannot check (anything but EVE-NG's sha256) comes without one: named, an admin sets it.
        None comes from a database that server had stopped using: its twinax's own store has who was deleted and what was
        changed since (an account deleted there could sign in here, with its old password)."""
        store = next((f"{p}/accounts.json" for p in RIGHTS[self.src.isdir("/opt/unetlab")][0]
                      if self.src.exists(f"{p}/accounts.json") or self.src.islink(f"{p}/accounts.json")), None)
        if store:
            self.account_report = {"listed": [], "own_store": store}
            self.notes.append(f"accounts: none taken from the old database: that server's twinax kept its own ({store}), newer than "
                              "it. They come with its backup: restore the newest one in Backups")
            say("accounts: none taken from the old database, they come with the old twinax's backup")
            return
        rows = self.account_rows()
        inactive = sorted(str(r["username"]) for r in rows if r["active"] is False)
        rows = [r for r in rows if r["active"] is not False]
        unusable = sorted(str(r["username"]) for r in rows if r["hash_kind"] != "sha256-unsalted")
        lesser = sorted(f"{r['username']} ({r['role']})" for r in rows if platform_role(r["role"]) != "admin")
        self.account_report = {"listed": sorted(str(r["username"]) for r in rows), "inactive": inactive,
                               "no_password": unusable, "role_was": lesser}
        if self.plan.accounts_unread:       # the old database could not be read: the run says so, and ends in error
            self.account_report["failed"] = "; ".join(self.plan.accounts_unread)
            what = ("the old database's own files could not be read" if rows       # an older dump's accounts still come
                    else "not brought, the old database could not be read")
            self.notes.append(f"accounts: {what} ({self.account_report['failed']})")
            say(f"failed accounts: {self.account_report['failed']}")
        rights = self.old_rights([str(r["username"]) for r in rows])
        if rights is None:                  # its rights file is there and unreadable: no account comes as an administrator
            self.account_report["failed"] = "twinax was on the old server and its rights file (policy.json) is missing or could not be read" \
                + (f" ({self.rights_hidden} leads to a disk that is not here)" if self.rights_hidden else "")
            self.notes.append(f"accounts: not brought, {self.account_report['failed']}: they would all be administrators here. Mount "
                              "the disk it is on and run again, or add --accept-unread: they then all come as users")
            say(f"failed accounts: {self.account_report['failed']}")
            return
        # an earlier twinax install's own roles, folder locks and limits: EVE's role column says "admin" for everyone, the
        # real rights were in policy.json (audit 12-13, E3-01: every account came as an administrator)
        lesser = [x for x in lesser if x.rsplit(" (", 1)[0] not in rights]
        there = {str(r["username"]): {"role": platform_role(r["role"])} for r in rows}
        rights_here = {**{n: e for n, e in there.items() if e["role"] != "admin"}, **rights}
        self.account_report["role_was"] = lesser
        self.account_report["rights_brought"] = sorted(rights)
        if not (do and rows and self.import_users):
            return
        # a hash twinax cannot check comes as no password at all ("none:"), never as stored text: import_users keeps any
        # "scheme:..." verbatim and sign-in trusts its scheme and cost (an old disk's pbkdf2 with 10^12 rounds hung the
        # master's sign-in: review 12-11 round 5, item 1)
        got = self.import_users([{**{k: v for k, v in r.items() if k not in ("active", "role", "hash_kind")},
                                  **({} if r["hash_kind"] == "sha256-unsalted" else {"password": None}),
                                  **({"rights": rights_here[str(r["username"])]} if str(r["username"]) in rights_here else {})} for r in rows])
        self.account_report.update(got)
        added = set(got.get("added", []))
        self.account_report["rights_brought"] = sorted(n for n in rights if n in added)     # one already here keeps its own
        self.account_report["no_password"] = [n for n in unusable if n in added]
        self.account_report["role_was"] = [n for n in lesser if n.rsplit(" (", 1)[0] in added]
        say(f"accounts: {len(got['added'])} brought, {len(got['kept'])} already here"
            + (f"; switched off there, not brought: {', '.join(inactive)}" if inactive else "")
            + (f"; not administrators there, nor here: {', '.join(self.account_report['role_was'])}" if self.account_report["role_was"] else "")
            + (f"; without a password until an admin sets one: {', '.join(self.account_report['no_password'])}"
               if self.account_report["no_password"] else "")
            + (f"; a name twinax does not take (letters, digits, _ . @ - only), not brought: {', '.join(got['refused'])}"
               if got.get("refused") else ""))
        if got.get("no_admin"):
            self.account_report["failed"] = ("no account here is an administrator: give one the role, as root, with "
                                             f"`python3 {os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}/accounts.py admin NAME`")
            self.notes.append("accounts: " + self.account_report["failed"])
            say(f"failed accounts: {self.account_report['failed']}")

    def definitions(self, do, say):
        """The old server's own device templates (its custom list, and those twinax edited there) as definitions of the
        admin's own in <data>/devices, the form Images > Templates writes (audit 12-13, D1-03: never brought, their devices
        came as an unknown type and started without their options). One here changed since is never replaced (decide)."""
        import devdefs
        from labyaml.yamlsub import dumps
        by = {}
        for it in self.plan.definitions:
            if it.kind == "template" and it.info.get("custom"):
                by.setdefault(str(it.info.get("template")), {})[str(it.info.get("vendor"))] = it
        for name, its in sorted(by.items()):
            dest = os.path.join(self.data, "devices", name + ".yaml")
            row = {"what": ", ".join(sorted(i.path for i in its.values())), "to": dest, "size": 0, "action": "failed"}
            try:
                if not devdefs._NAME.fullmatch(name):
                    raise ValueError("not a name a definition can have")
                texts = {v: self.src.read_text(i.path, None) for v, i in its.items()}
                if None in texts.values():
                    raise ValueError("it could not be read")
                text = dumps(devdefs.from_templates(texts))
                want = hashlib.sha256(text.encode()).hexdigest()
                row.update(size=len(text.encode()), action=self.decide(dest, want, "file", None))
                if row["action"] == "kept":
                    row["kept_as"] = os.path.join(self.data, "movein", "kept", dest.lstrip("/"))
                if do and row["action"] in ("copy", "kept"):
                    target = row.get("kept_as") or dest
                    with self._copying(target) as placing:
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        with open(target + PART, "w", encoding="utf-8") as f:
                            f.write(text)
                            f.flush()
                            os.fsync(f.fileno())
                        os.chmod(target + PART, 0o644)
                        placing(want)
                        os.replace(target + PART, target)
                        self._note(target, {"source": want, "here": want})
                    row["done"] = True
            except Exception as e:                          # one bad template stops only itself, named
                row.update(action="failed", why=f"{type(e).__name__}: {e}")
            if do and row["action"] != "same":
                say(f"{row['action']:6} template {name} -> {dest}" + (f": {row['why']}" if row.get("why") else ""))
            self.rows.append(row)

    def not_brought(self):
        """Each thing the old server holds that this copy does not bring, with why and what to do: nothing is left in
        silence (audit 12-13, E3-02, E3-05). -> [{what, why, paths, unless}]: one with `unless` ends the run in error
        until that option is given."""
        out = []
        def add(what, why, items, unless=None):
            if items:
                out.append({"what": what, "why": why, "paths": sorted(items), "unless": unless})
        backups = sorted(os.path.basename(i.path) for i in self.plan.owner_files if i.kind == "backup" and BACKUP_NAME.fullmatch(os.path.basename(i.path or "")))
        add("an earlier twinax's data", "its save points, history, config sets, cluster pairing, rights and settings come with "
            "its backup: restore the newest old backup in Backups" + (f" ({backups[-1]}, brought by this copy)" if backups
            else " (make one on the old server first)" if self.src.isdir("/opt/unetlab") else " (the one this folder was unpacked from)")
            + ", then run this copy again; or add --without-twinax-data",
            [] if self._old_backup_restored(backups) else [i.path for i in self.plan.owner_files if i.kind == "twinax-data"],
            unless="--without-twinax-data")
        hid = self.src.hidden_by(NEWER)
        add(f"the old server's later twinax folder ({NEWER})", "the labs, images, captures and backups it used last; this copy reads the "
            f"older folders only. Restore the newest backup of {NEWER}/backups here, copy what you need of its images and "
            "captures by hand, then add --without-twinax-data",
            ([hid] if hid else [p for p in (Source.join(NEWER, e) for e in self.src.listdir(NEWER))
                                if not self.src.isdir(p) or self.src.listdir(p) or self.src.hidden_by(p)])
            if self.src.isdir("/opt/unetlab") else [], unless="--without-twinax-data")
        add("files that look like backups", "not a backup name Backups lists: copy it by hand if you need it",
            [i.path for i in self.plan.owner_files if i.kind == "backup" and not BACKUP_NAME.fullmatch(os.path.basename(i.path or ""))])
        add("the old machine's own files", "home folders and what was kept in /opt or /srv: take what you need by hand",
            [i.path for i in self.plan.owner_files if i.kind in ("folder", "file")])
        add("settings of the old machine itself", "network, proxies, SSH host keys, VPN, services: set them on this machine "
            "if you need them", [i.path for i in self.plan.settings if i.path])
        add("configs the old platform made", "a file in a device's folder would skip its day-0: the device's saved state "
            "comes with its disks", [i.path for i in self.plan.configs if os.path.basename(i.path or "") != "startup.vpc"])
        add("the old platform's templates", "twinax's own device definitions take their place (custom ones come, converted)",
            [i.path for i in self.plan.definitions if i.kind == "template" and not i.info.get("custom")])
        add("icons", "twinax draws its own symbol for each kind of device",
            [i.path for i in self.plan.definitions if i.kind == "icon"])
        tops = READ_TOPS[self.src.isdir("/opt/unetlab")]
        blind = [u for u in self.plan.unknown if u.get("reason") == LINK_REASON
                 or str(u.get("reason", "")).startswith("this folder could not be read")]
        add("links and folders not read", "what is behind them was not looked at: mount or copy it to its own place on the "
            "old disk and run again, or add --accept-unread",
            [u["path"] for u in blind if any(u["path"].startswith(t + "/") for t in tops)
             or any((t + "/").startswith(u["path"] + "/") for t in (*tops, *ROOTS))        # at one, or above it: a link that works
             and (u.get("reason") != LINK_REASON or self.src.hides(u["path"]))],           # was read through
            unless="--accept-unread")
        return out

    def _restored_here(self):
        """What was restored here (backup._mark_restored): names, and marks."""
        try:
            with open(os.path.join(self.data, "restored-backups.json")) as f:
                done = json.load(f)
        except (OSError, ValueError):
            return []
        return [n for n in done if isinstance(n, str)] if isinstance(done, list) else []

    def _restored_lab(self, dest, here):
        """Is the file at `dest` (its hash) in the lab folder what a restore of one of the old server's backups put there? Then it
        is that server's older version, nobody's edit: the copy asks for that restore itself, and then kept every lab
        edited there after the backup at the older one, the newest set aside where a button deletes it."""
        if not self.lab_root or not dest.startswith(self.lab_root + "/"):
            return False
        if self.restored is None:
            self.restored, done = set(), self._restored_here()
            for it in self.plan.owner_files:
                if it.kind != "backup" or os.path.basename(it.path or "") not in done:
                    continue
                try:                                         # one that cannot be read to its end proves what was read of it
                    with self.src.open(it.path) as f, tarfile.open(fileobj=f, mode="r|gz") as t:
                        for m in t:
                            if m.isfile() and m.name.startswith("labs/"):
                                h, r, raw = hashlib.sha256(), t.extractfile(m), None
                                if m.name.endswith(labpath.OLD):     # restored here, it became twinax's own format
                                    raw = r.read()
                                    with contextlib.suppress(ValueError, RecursionError):
                                        raw = labstore.text(labstore.parse(raw).tree).encode()
                                for b in [raw] if raw is not None else iter(lambda: r.read(CHUNK), b""):
                                    h.update(b)
                                self.restored.add((labpath.address(m.name[5:]), h.hexdigest()))
                except (OSError, EOFError, tarfile.TarError, zlib.error):
                    pass
        return (os.path.relpath(dest, self.lab_root), here) in self.restored

    def _old_backup_restored(self, names):
        """Has one of the old server's backups been restored here? The names in this server's data folder say nothing: every
        install has the same ones (Duet's round 3, E3-N7)."""
        own = os.path.basename(self.src.root)             # an unpacked backup is its own: by its folder's name, or by what
        mark = ""                                         # it says of itself (backup._own_mark)
        with contextlib.suppress(OSError):
            mark = "sha256:" + self.src.sha256("/backup.json")
        return any(n in (*names, own, own + ".tar.gz", mark) for n in self._restored_here())

    def licence_note(self):
        """An IOL licence line is for one machine's name: without this one's, every IOL device stops at its start (cutover
        12-10). The file judged is the one this server has after the copy: its own when that one stays (recheck 5, F5)."""
        import iolicence
        live = os.path.join(self.images, "iol", "bin", "iourc")
        for it in self.plan.licences:
            if os.path.basename(it.path or "") != "iourc":
                continue
            brought = any(r["to"] == live and r["action"] in ("copy", "same") for r in self.rows)
            if self.host not in iolicence.hosts(self.src.host(it.path) if brought else live):
                self.notes.append(f"the IOL licence file has no key for this machine ({self.host}): IOL devices stop at their start "
                                  "until you add yours in Cluster, \"IOL licence missing\"")

    def cloud_table(self):
        """{"pnet<n>": cloud id} of the old server's Clouds 1..8 that sat on a card."""
        out = {}
        for it in self.plan.hostnet:
            i, name = it.info, it.name
            if it.kind != "bridge" or not name.startswith("pnet") or not name[4:].isdigit() or not 1 <= int(name[4:]) <= 8:
                continue
            import outside
            if not i.get("cards"):                           # no card: a private network, written down: left out, the first
                out[name] = outside.PRIVATE + name[4:]       # start fixed it to this machine's card n (12-09, C18)
                continue
            net = None
            try:                                             # netplan lists every address, comma-joined: the first IPv4
                a = next((x.strip() for x in str(i.get("address") or "").split(",") if "." in x), "")   # one (agy 4)
                if a:
                    net = ipaddress.ip_interface(a if "/" in a or not i.get("netmask") else f"{a}/{i['netmask']}").network
            except ValueError:
                net = None
            if net and net.version == 4:
                out[name] = outside.lan_tag(net)
            elif self.card_here(i["cards"][0]):
                out[name] = outside.CARD + i["cards"][0]
            else:                                            # EVE names eth1..eth8 on every install, card or not (12-09)
                out[name] = outside.PRIVATE + name[4:]
                self.notes.append(f"Cloud{name[4:]} sat on {i['cards'][0]}, which this machine does not have: it stays a "
                                  "private network, as it was without that card; pin it to a card in the editor if needed")
        return out

    # ---------------------------------------------------------------- the run
    def _settle(self, dest, here):
        """What is at `dest` now (its hash), and the entry of a copy that was cut made plain: the one before it, its own, or
        none (a file that is neither)."""
        self.seen[dest] = here
        was = self.ledger.get(dest)
        if isinstance(was, dict) and was.get("pending"):
            if was.get("here") == here:
                self.ledger[dest] = {k: was.get(k) for k in ("source", "here")}
            elif was.get("rest") and was["rest"] == _past_header(dest):
                self.ledger[dest] = {"source": (was.get("was") or {}).get("source"), "here": here}   # only repointed (E3-N5)
            else:
                self.ledger[dest] = (was.get("was") or {}) if was.get("pre") == here else {}

    @staticmethod
    def _stat_of(path):
        try:
            st = os.lstat(path)
        except OSError:
            return None
        return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def _still(self, target):
        """Just before `target` is replaced: is it still what decide() saw, and free? Its fate was decided before the first
        copy, hours earlier on big disks: a device that wrote it, or started on it, since then lost that."""
        if target not in self.stats:
            return                                           # a place of this copy's own (kept/, other-pods/)
        if os.path.isdir(target):
            ok = not upper_in_use(target) and (not os.listdir(target) or _tree_sig(target) == self.seen.get(target))
        else:
            now = self._stat_of(target)
            ok = now == self.stats[target] and (now is None or not self.held([target]))
        if not ok:
            raise ChangedHere(f"{target} was written or opened here while the copy ran")

    @contextlib.contextmanager
    def _copying(self, target):
        """A copy to `target`, journaled before it starts and, through what this gives, just before it takes its place: a
        run killed at any point leaves what decide() needs. One that fails leaves the entry as it was."""
        old = self.ledger.get(target)
        cut = {"pending": True, "pre": self.seen.get(target), "was": old}
        self._note(target, cut)
        placed = []
        def placing(here, source=None):
            self._still(target)
            placed.append(1)
            self._note(target, {**cut, "source": source or here, "here": here})
        try:
            yield placing
        except BaseException:
            if not placed:
                self._note(target, old or {})
            raise

    def decide(self, dest, want, kind, it):
        """-> "copy" | "same" | "kept" (the source's copy goes under kept/) | "busy". A file whose copy was cut (its entry is
        `pending`) is ours when it is what was there before that copy, or what the copy was putting there; anything else
        was written here since, and is never overwritten (Duet's round 3, E3-N1: any file there was taken for ours). A file
        with no entry that is the source's own, whole or with only another disk header, is this copy's (put in place by
        hand, or its ledger was lost): recorded, or every later top-up set the newer source aside."""
        self.stats[dest] = self._stat_of(dest)
        if kind == "tree":
            if not os.path.isdir(dest):
                return "copy"
            running = upper_in_use(dest)                     # a container running here: its layer is never replaced under it
            if not os.listdir(dest):                         # (final review 12-09, C1), one it has written nothing in yet
                return "busy" if running else "copy"         # included: what it writes next went into a deleted folder (M8)
            self._settle(dest, _tree_sig(dest))
            if running:
                return "busy"
            here = self.seen[dest]
            if not self.ledger.get(dest) and _tree_sig(dest, ctime=False) == _tree_sig(self.src.host(it.path), ctime=False) \
                    and _layer_marks(dest) == _layer_marks(self.src.host(it.path)):
                self.ledger[dest] = {"source": want, "here": here}
            was = self.ledger.get(dest) or {}
            if want and was.get("source") == want:
                return "same"                                # nothing new on the old server, whatever was written here (Duet E-202)
            return "copy" if was.get("here") == here else "kept"
        if not os.path.exists(dest):
            return "copy"
        here = _sha(dest)
        self._settle(dest, here)
        was = self.ledger.get(dest) or {}
        if want and here == want:
            self.ledger[dest] = {"source": want, "here": here}
            return "same"
        if want and not was and it is not None and (_past_header(dest) or 0) == _past_header(self.src.host(it.path)):
            was = self.ledger[dest] = {"source": want, "here": here}
        if was.get("here") != here and not self._restored_lab(dest, here):
            # used here since: never overwritten. With nothing new on the old server its copy is not kept aside either: that
            # was one more of every used disk (Duet E-202)
            return "same" if want and was.get("source") == want else "kept"
        if want and was.get("source") == want and was.get("here") == here:
            return "same"                                    # ours, only repointed at its image's new place
        return "busy" if self.held([dest]) else "copy"

    def run(self, do=False, say=print):
        jobs = self.jobs()
        self.clouds = self.cloud_table()
        if do and any(dest.startswith(self.backups + "/") for _, dest, _ in jobs):
            os.makedirs(self.backups, mode=0o700, exist_ok=True)   # root only, as backup.py keeps it (CB-31)
        # a device's disks go to the agent's lab folder only for a lab whose file is placed here (or already here): one
        # under an id no lab file carries is swept by the agent as a lab that is gone (audit 12-13, E3-06: a lab kept
        # aside lost its devices' state). Its disks are then kept aside beside it, said once. Labs come first in jobs().
        # Every file's fate is decided first (decide hashes what is here: once), then the room for all of them is checked
        # before anything is written (E3-09), then the writes.
        here_ids, told, plan, planned, cut = None, set(), [], set(), []
        for it, dest, kind in jobs:
            want = it.sha256 or (it.secret or {}).get("sha256")
            if dest in self.made:
                want = hashlib.sha256(self.made[dest]).hexdigest()
            if kind == "tree":                       # (a folder that cannot be read: os.walk and the marks say so in the hash)
                want = f"{want}+{_layer_marks(self.src.host(it.path))}"
            lab, lid = self._disks_lab(dest), self.ids.get(dest)
            if (lab or lid) and here_ids is None:
                here_ids = self._lab_ids_here()
            # renamed, moved or put in the Trash here since an earlier copy: never a second lab of one id (Duet E-201)
            there = here_ids.get(lid) if lid else None
            moved = bool(there) and dest not in there
            if moved:
                self.notes.append(f"{dest}: this lab is here already as {os.path.relpath(sorted(there)[0], self.lab_root)}: "
                                  "the old server's copy of it is kept aside")
            for p in (dest, os.path.join(self.data, "movein", "kept", dest.lstrip("/"))):      # read before decide() settles it
                if (self.ledger.get(p) or {}).get("pending"):
                    cut.append(p + ".part")
            try:
                if do and kind == "tree":
                    self._swap_cut(dest)
                act = "kept" if moved or lid == "" or (lab and lab.lower() not in planned and lab.lower() not in here_ids) else self.decide(dest, want, kind, it)
            except OSError as e:
                act = "failed"
                self.notes.append(f"{dest}: could not be read ({e})")
            if it.kind == "lab" and act in ("copy", "same"):
                planned.add(self.ids.get(dest))
            plan.append((it, dest, kind, want, lab, act))
        if do:
            for left in set(cut) - {d for _, d, *_ in plan}:      # the half copy of a run of an older version, up to a whole disk (Duet V-25)
                with contextlib.suppress(OSError):
                    shutil.rmtree(left) if os.path.isdir(left) and not os.path.islink(left) else os.remove(left)
            self._room_for([(it, os.path.join(self.data, "movein", "kept", dest.lstrip("/")) if act == "kept" else dest)
                            for it, dest, _, _, _, act in plan if act in ("copy", "kept")])
        placed, ours = set(), {d for _, d, *_ in plan}
        for it, dest, kind, want, lab, act in plan:
            if lab and lab.lower() not in placed and lab.lower() not in here_ids:
                act = "kept"                                 # its lab's file was not placed (kept aside, failed, not on the disk)
                if lab not in told:
                    told.add(lab)
                    self.notes.append(f"lab {lab}: its file is not placed here (kept aside, failed or gone from the old disk): "
                                      f"its devices' disks are kept under "
                                      f"{os.path.join(self.data, 'movein', 'kept', self.labs.lstrip('/'), lab)}; put the lab "
                                      f"file in place, move them to {os.path.join(self.labs, lab)}, then run the copy again: it "
                                      "points them at their images' new place")
            row, tries = {"what": it.path or it.name, "to": dest, "size": it.size, "action": act}, 0
            if act == "kept":
                row["kept_as"] = os.path.join(self.data, "movein", "kept", dest.lstrip("/"))
            if do and kind == "tree" and os.path.isdir(dest + ".old"):      # the layer before this one, of a run killed as it ended
                if act == "same":
                    shutil.rmtree(dest + ".old", ignore_errors=True)
                elif act != "copy":                          # the only one of its state until a copy is in (readers 12-15, R7)
                    self.notes.append(f"{dest}.old: the layer an earlier run was replacing when it was cut; it stays until a copy is in place")
            if do and kind != "tree":                         # a PART a killed copy left (final list 55): a copy here rewrites it,
                kept = os.path.join(self.data, "movein", "kept", dest.lstrip("/"))      # anything else leaves it for good
                for left, by in ((dest + PART, "copy"), (kept + PART, "kept")):
                    if act != by and left not in ours:       # never a file of the old server that is called so
                        try:
                            os.remove(left)
                        except OSError:
                            pass
            while do and act in ("copy", "kept"):
                target = row.get("kept_as") or dest
                try:
                    with self._copying(target) as placing:
                        if kind == "tree":
                            self._tree(self.src.host(it.path), target, lambda sig: placing(sig, want))
                            self._note(target, {"source": want, "here": _tree_sig(target)})
                        else:
                            new = self._new_dirs(target)
                            got = _write(self.src, it.path, target, want, placing, self.made.get(dest))
                            self._note(target, {"source": got, "here": got})
                    if kind != "tree":
                        if self.lab_root and target.startswith(self.lab_root + "/") and os.getuid() == 0:
                            st = os.stat(self.lab_root)      # a lab's file belongs to its folder's owner (labs.own_like's rule)
                            for p in [target, *new]:
                                os.chown(p, st.st_uid, st.st_gid)
                    row["done"] = True
                except ChangedHere as e:                     # decided again; one that something keeps writing is "busy"
                    tries += 1
                    try:
                        act = self.decide(dest, want, kind, it) if tries < 4 else "busy"
                    except OSError as e2:
                        act, e = "failed", e2
                    row.update(action=act, why=str(e))
                    if act == "kept":
                        row["kept_as"] = os.path.join(self.data, "movein", "kept", dest.lstrip("/"))
                    if act in ("copy", "kept"):
                        continue
                except (OSError, subprocess.SubprocessError) as e:
                    row.update(action="failed", why=str(e))
                if row["action"] == "copy":
                    row.pop("why", None)                     # changed, then free again: it came
                say(f"{row['action']:6} {row['what']} -> {target}" + (f": {row['why']}" if row.get("why") else ""))
                break
            if it.kind == "lab" and (row["action"] == "same" or (row["action"] == "copy" and (row.get("done") or not do))):
                placed.add(self.ids.get(dest))
            self.rows.append(row)
        self.definitions(do, say)
        self.container_images(do, say)
        self.licence_note()
        if do:
            self._save_ledger()
            self._write_clouds()
            nodes = {os.path.join(self.labs, *os.path.relpath(r["to"], self.labs).split(os.sep)[:2]) for r in self.rows
                     if r["to"].startswith(self.labs + "/") and not r["to"].endswith("/upper") and r["action"] in ("copy", "same")}
            # an image whose file here is not the old server's (kept, failed, busy): a device on it would read other
            # bytes as its base, silently. That device stays on its old base, named (final review 12-09, C8)
            unsafe = {r["to"] for r in self.rows if r["to"].startswith(self.images + "/") and r["action"] not in ("copy", "same")}
            # an image can itself be an overlay of another image (addons/qemu/<a>/ over addons/qemu/<b>/): its header named
            # the old server's folder (agy 4). Its own folder is rebased like a device's, when it is our copy
            nodes |= {os.path.dirname(r["to"]) for r in self.rows if r["to"].startswith(self.images + "/") and r["action"] in ("copy", "same")}
            for node in sorted(nodes):                       # each device's overlays on their images' new place
                try:
                    self._repoint(node, unsafe)
                except OSError as e:                         # one disk that cannot be read stops only its own device
                    self.rebased.append({"overlay": node, "state": "failed", "why": str(e)})
            self._save_ledger()
        # last, once every file, the ledger, the Clouds and the overlays are in place: an account store that refuses
        # the rows stops nothing else (review 12-11 item 2), it is said and the run ends in error
        try:
            self.accounts(do, say)
        except Exception as e:
            self.account_report = {**getattr(self, "account_report", {}), "failed": f"{type(e).__name__}: {e}"}
            self.notes.append(f"accounts: not brought ({e}); everything else is in place: run the copy again once that is fixed")
            say(f"failed accounts: {e}")
        aside = sum(os.lstat(os.path.join(d, f)).st_size for top in ("kept", "other-pods")
                    for d, _, files in os.walk(os.path.join(self.data, "movein", top)) for f in files) if do else 0
        if aside:                                            # (audit 12-13, E3-08)
            self.notes.append(f"{(aside >> 20) + 1} MB are kept aside under {os.path.join(self.data, 'movein')} (kept, other-pods): "
                              "every backup carries them until you delete them")
        return self.report()

    def _repoint(self, node, unsafe):
        """The overlays of one device's folder on their images' new place."""
        rows = self.rebase(ADDONS, self.images, where=[node], dry_run=True)
        bad = [r for r in rows if r.get("new") in unsafe]
        if bad:
            for r in bad:
                self.rebased.append({**r, "state": "refused", "why": f"{r['new']} here is not the old server's "
                                     "image (its copy is under movein/kept/): this device stays on its old base"})
            return
        before = {r["overlay"]: self.ledger[r["overlay"]] for r in rows if r.get("state") == "would" and self.ledger.get(r["overlay"])}
        for p, was in before.items():                # cut between the new header and its note: known by the rest of the file
            self._note(p, {"pending": True, "pre": was.get("here"), "was": was, "rest": _past_header(p)})
        for r in self.rebase(ADDONS, self.images, where=[node], dry_run=False):
            was = before.pop(r["overlay"], None) or self.ledger.get(r["overlay"])
            if r["state"] != "done":
                self.rebased.append(r)
            if was:
                self._note(r["overlay"], {**was, "here": _sha(r["overlay"])} if r["state"] == "done" else was)   # a new header is still our copy
        for p, was in before.items():
            self._note(p, was)

    def _room_for(self, writes):
        """Refuse before any write when a file system cannot take what goes to it and keep ROOM_SPARE free (E3-09: the
        copy ran the server's own disk full). `writes`: [(item, target)]."""
        need = {}
        for it, target in writes:
            d = target
            while not os.path.exists(d):
                d = os.path.dirname(d)
            dev = os.stat(d).st_dev
            need.setdefault(dev, [d, 0])[1] += it.size or 0
        for d, n in need.values():
            free = shutil.disk_usage(d).free
            if free < n + ROOM_SPARE:
                raise NoRoom(f"{n >> 20} MB to copy to the disk of {d} and {free >> 20} MB free there ({ROOM_SPARE >> 20} MB "
                             "stay free for the server): make room, then run the copy again")

    def _disks_lab(self, dest):
        """The lab id of a device disk bound for the agent's lab folder, when labs come with this copy; else None."""
        if not self.lab_root or not dest.startswith(self.labs + "/"):
            return None
        lab = os.path.relpath(dest, self.labs).split(os.sep)[0]
        return lab if _ok_name(lab) else None

    def _lab_ids_here(self):
        """{id: the lab files under the lab root that carry it}, in either format, the Trash's too."""
        out = {}
        for root, _, files in os.walk(self.lab_root):
            for f in files:
                if labpath.names_lab(f):
                    with contextlib.suppress(OSError):
                        path = os.path.join(root, f)
                        out.setdefault((labstore.id_of(path) or "").lower(), set()).add(path)
        out.pop("", None)
        return out

    @staticmethod
    def _new_dirs(path):
        """The folders a write of `path` will make."""
        out, d = [], os.path.dirname(path)
        while d and not os.path.exists(d):
            out.append(d)
            d = os.path.dirname(d)
        return out

    def _swap_cut(self, target):
        """A run killed between the two renames of _tree left the layer that was here as .old and none in its place: it goes
        back first. It was deleted before the new copy was made, and a source that then failed left the device with none
        (readers 12-15, M7). Over an empty folder only when it is whole, as the journal has it: that empty one may be the
        finished copy of a wiped device, and .old half removed (R4)."""
        old = target + ".old"
        if not os.path.isdir(old):
            return
        if os.path.isdir(target):
            e = self.ledger.get(target) or {}
            if os.listdir(target) or upper_in_use(target) or _tree_sig(old) not in (e.get("pre"), (e.get("was") or {}).get("pre")):
                return
        os.replace(old, target)

    def _tree(self, host_src, target, placing=lambda sig: None):
        """A container's writable layer, as it is: its deleted-file marks (device nodes) and folder marks (attributes) kept."""
        os.makedirs(os.path.dirname(target), exist_ok=True)
        self._swap_cut(target)                               # (a copy kept aside is written the same way)
        part, old = target + PART, target + ".old"
        shutil.rmtree(part, ignore_errors=True)
        p = subprocess.run(["cp", "-a", "--sparse=always", host_src.rstrip("/"), part], capture_output=True, text=True, timeout=3600)
        if p.returncode != 0:
            shutil.rmtree(part, ignore_errors=True)
            raise OSError((p.stderr or "cp failed").strip()[-300:])
        # every file as the source has it once the copy is done (a ctime is never copied): a container still running on
        # the old server gave a torn layer, recorded as copied (audit 12-13, E3-10)
        if _tree_sig(host_src.rstrip("/"), ctime=False) != _tree_sig(part, ctime=False):
            shutil.rmtree(part, ignore_errors=True)
            raise OSError("it changed on the source while it was copied: stop that device on the old server, then run the "
                          "copy again")
        try:
            placing(_tree_sig(part))
        except BaseException:
            shutil.rmtree(part, ignore_errors=True)
            raise
        shutil.rmtree(old, ignore_errors=True)               # only now that a copy is there to take its place (R7)
        if os.path.isdir(target):                            # empty, or ours from an earlier run, unchanged since: replaced,
            os.replace(target, old)                          # by two renames (cut half removed, it was nobody's any more)
        try:
            os.replace(part, target)
        except OSError:
            with contextlib.suppress(OSError):
                os.replace(old, target)                      # the layer that was here: never a device left without one
            shutil.rmtree(part, ignore_errors=True)
            raise
        shutil.rmtree(old, ignore_errors=True)

    def _save_ledger(self):
        os.makedirs(os.path.dirname(self.ledger_path), exist_ok=True)
        with open(self.ledger_path + ".tmp", "w") as f:
            json.dump(self.ledger, f, indent=1, sort_keys=True)
        os.replace(self.ledger_path + ".tmp", self.ledger_path)
        try:
            os.remove(self.journal_path)                     # all of it is in the ledger now
        except OSError:
            pass

    def _note(self, target, entry):
        """One ledger entry, at once on disk (the journal, folded into the ledger at its next save)."""
        self.ledger[target] = entry
        os.makedirs(os.path.dirname(self.journal_path), exist_ok=True)
        with open(self.journal_path, "a") as f:
            f.write(json.dumps({"to": target, **entry}) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def _write_clouds(self):
        """The old server's choice wins over a meaning twinax fixed by itself meanwhile; the change is named."""
        if not self.clouds:
            return
        import outside
        path = os.path.join(self.data, "engine", "clouds.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".lock", "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            table = outside.read(path)
            for k, v in self.clouds.items():
                if table.get(k) not in (None, v):
                    self.notes.append(f"Cloud{k[4:]} was {table[k]} here; it is now the old server's {v}")
            new = {**table, **self.clouds}
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(new, f, indent=1, sort_keys=True)
            os.replace(path + ".tmp", path)

    def report(self):
        by = {}
        for r in self.rows:
            by.setdefault(r["action"], []).append(r)
        return {"platform": self.plan.platform, "counts": {k: len(v) for k, v in sorted(by.items())},
                "bytes": sum(r["size"] or 0 for r in self.rows if r["action"] in ("copy", "kept")),
                "kept": by.get("kept", []), "busy": by.get("busy", []), "failed": by.get("failed", []),
                "other_pods": [r for r in self.rows if "/movein/other-pods/" in r["to"]], "parked_labs": sorted(set(self.parked)),
                "clouds": self.clouds, "not_repointed": self.rebased, "notes": self.notes,
                "accounts": getattr(self, "account_report", {}),
                "not_brought": self.not_brought(), "unknown": self.plan.unknown, "skipped": self.plan.skipped,
                "cannot_carry": self.plan.cannot_carry, "warnings": self.plan.warnings}


def copy(root, do=False, images=None, agent_labs=None, data=None, say=print, accept_unread=False):
    src = Source(root)
    given = data is not None                # a test's own folder: no image store, no lab folder of this server
    data = os.path.realpath(data or os.environ.get("TWINAX_DATA") or "/var/lib/twinax/data")
    if not do:
        return _copy(src, None, data, given, images, agent_labs, do, say, accept_unread)
    from . import rawdb
    import registry
    work = os.path.join(data, "movein")
    os.makedirs(work, exist_ok=True)
    with open(os.path.join(work, ".lock"), "a") as lk:
        try:                                # two copies at once stopped each other's database server (review 12-11 item 4)
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("another copy of the old server is running: wait for it to end") from None
        rawdb.clean(work)                   # what a cut run left: its server, its mounted root, its copy of the database
        # the old database's own files, no dump: read by a private server whose image is in a store of its own: never
        # one of the user's in Images, never in a backup, and removed after the run (live 12-11: 983 MB nobody sees
        # nor can delete; getting it again costs ~15 s at the next top-up)
        own = os.path.join(work, "db-server")
        raw_db = lambda datadir, db: rawdb.dump(datadir, db, work, os.path.join(own, "ctr"),
                                                store=registry.Store(os.path.join(own, "oci")), say=say)
        try:
            return _copy(src, raw_db, data, given, images, agent_labs, do, say, accept_unread)
        finally:
            shutil.rmtree(own, ignore_errors=True)


def _copy(src, raw_db, data, given, images, agent_labs, do, say, accept_unread=False):
    import imagepaths
    plan = scan(src, raw_db=raw_db)
    if plan.platform not in ("eve", "pnetlab"):
        raise ValueError("a GNS3 project's disks come with its lab import, not with this copy: bring each project with "
                         "python3 -m movein.gns3lab <project folder>")
    return Copier(src, plan, images or imagepaths.IMAGES_ROOT, agent_labs or imagepaths.AGENT_LABS,
                  data, oci=None if given else imagepaths.oci_root(),
                  lab_root=None if given else "/var/lib/twinax/labs",              # core.LABS (importing core makes its folders)
                  import_users=None if given else _import_users, accept_unread=accept_unread).run(do, say)


def _import_users(rows):
    import policy
    # rights come from the policy, not the store's "role": each account brought has its admin entry before it exists, or
    # none is brought (D10; review 12-11 rounds 7 and 8, item 1)
    return policy.bring_accounts(rows)


def main(argv):
    if not argv or argv[0].startswith("-"):
        sys.exit("usage: python3 -m movein.copystep <old server's disk, mounted read-only> [--do] [--accept-one-copy] "
                 "[--without-twinax-data] [--accept-unread]")
    do = "--do" in argv[1:]
    import signal
    for s in (signal.SIGTERM, signal.SIGHUP):     # a stop or a dropped ssh still runs every `finally` (rawdb's clean-up)
        signal.signal(s, lambda n, _: sys.exit(128 + n))
    with contextlib.suppress(AttributeError):     # a file name in another encoding is printed, never a traceback
        sys.stdout.reconfigure(errors="backslashreplace")
    t0 = time.time()
    try:
        rep = copy(argv[0], do=do, say=print if do else (lambda _: None), accept_unread="--accept-unread" in argv[1:])
    except (ValueError, NoRoom) as e:             # no setup found there, or a GNS3 machine's disk (E3-15, E3-N9)
        sys.exit(f"not copied: {e}")
    print(json.dumps({k: v for k, v in rep.items()}, indent=1, default=str))
    print(f"{'copied' if do else 'listed (nothing written; add --do to copy)'} in {time.time() - t0:.0f} s")
    # a device left on its old base (C6), or accounts the store refused: an error too; so is a lab several users ran, whose
    # other copies were kept aside, until the owner says one copy is right (--accept-one-copy: E3-04)
    # ... and what it leaves that needs a look (an earlier twinax's data, places it could not read: E3-02, E3-05)
    for n in rep["not_brought"]:
        if n["unless"] and n["unless"] not in argv[1:]:
            print(f"not brought: {n['what']} ({len(n['paths'])}): {n['why']}")
    return 1 if rep["failed"] or rep["busy"] or rep["not_repointed"] or rep["accounts"].get("failed") \
        or (rep["parked_labs"] and "--accept-one-copy" not in argv[1:]) \
        or any(n["unless"] and n["unless"] not in argv[1:] for n in rep["not_brought"]) else 0


if __name__ == "__main__":
    sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent")]
    sys.exit(main(sys.argv[1:]))

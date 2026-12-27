"""EVE-NG Community: what a server disk (mounted read-only) or an extracted backup holds, as a Plan.

Layout (public docs and the CE file tree): labs `/opt/unetlab/labs/**.unl` (XML: nodes, networks, text objects,
pictures, configs base64), images `/opt/unetlab/addons/{qemu/<template>-<version>/*,iol/bin,iol/lib,dynamips}`, the IOL
licence `iourc` beside the IOL images, device disks in run folders `/opt/unetlab/tmp/<pod>/<lab id>/<node id>/` (qcow2
overlays naming their base image by absolute path, IOL/Dynamips NVRAM), templates `/opt/unetlab/html/templates/{intel,
amd}`, custom templates listed in `html/includes/custom_templates.yml`, icons `html/images/icons`, accounts in MySQL
`eve_ng_db` (users, pods, html5), host bridges `pnet0..9` in `/etc/network/interfaces`, containers in `/var/lib/docker`.
An extracted twinax backup keeps `eve_ng_db.sql`, `labs/`, `data/` and `addons/` at its top.
"""
import base64, binascii, collections, hashlib, os, re
import xml.etree.ElementTree as ET

import imagepaths, labpath, labstore
from . import common
from .common import Item, Source, as_int, guarded, hash_of

LAB_ATTRS = {"name", "id", "version", "scripttimeout", "lock", "author"}
DISK_EXT = (".qcow2", ".qcow", ".img", ".vmdk", ".raw", ".vdi", ".iso")
MARKERS = {".lock", ".configured", ".prepared", ".running", ".started"}
HIDING = ("/var/lib/twinax-agent/labs", "/var/lib/twinax-console", "/var/lib/docker", "/var/lib/docker/overlay2",
          "/var/lib/docker/containers", "/var/lib/docker/image", "/var/lib/containerd", "/var/lib/mysql")   # looked at, or said to be missing
TWINAX_LABS, TWINAX_CONSOLE = "/var/lib/twinax-agent/labs", "/var/lib/twinax-console"     # the old server's own builder (E3-12)
TWINAX_RUNTIME = {"rootfs", "work", "wrapper.txt", "config.json.tmp"}               # made again by the agent at each start
FLASH = re.compile(r".*_(rom|bootflash|flash\d|disk\d|slot\d|nvram\.bak)$")   # a 2600's flash0/1 (full review 12-06, C17)
EVE_CTR = re.compile(r"^([0-9a-fA-F-]{36})-(\d+)-(\d+)$")
PLATFORM_CODE = "platform program files: twinax has its own"
ACCOUNT_SECRETS = ("password", "cookie", "session", "ip")


def _number(name):
    """A folder named by a number in ASCII digits ("²".isdigit() is True, but int("²") fails)."""
    return name.isascii() and name.isdigit()


def is_lab(src, f):
    """A lab file: `.unl`, or a later twinax's own YAML (never another program's `.yaml` kept among the labs)."""
    if f.endswith(labpath.OLD) or not labpath.is_lab(f):
        return f.endswith(labpath.OLD)
    try:
        return not labpath.foreign_text(src.read_bytes(f, 65536))
    except OSError:
        return True                                          # it cannot be read: named as such where the labs are read


def looks_like(src):
    if src.isdir("/opt/unetlab"):
        return True
    if src.isfile("/eve_ng_db.sql"):
        return True
    return src.isdir("/labs") and any(is_lab(src, f) for f in src.walk("/labs"))


def read(ctx):
    EveReader(ctx).run()


class EveReader:
    flavour = "EVE-NG"
    db_marker = "pods"                                     # the table that says which platform a dump came from
    db_name = "eve_ng_db"                                  # its own database: read first (review 12-11 round 4, item 5)
    MARKERS = ("pods", "lab_sessions")                     # every reader's db_marker (this one's, PnetReader's)
    DB_SLACK_S = 600       # database files this much newer than a dump: the server's own flush after it (round 4, item 4)

    def __init__(self, ctx):
        self.ctx, self.src, self.plan = ctx, ctx.src, ctx.plan
        if self.src.isdir("/opt/unetlab"):
            self.disk = True
            self.base, self.labs_root = "/opt/unetlab", "/opt/unetlab/labs"
            self.addons, self.tmp, self.html = "/opt/unetlab/addons", "/opt/unetlab/tmp", "/opt/unetlab/html"
            self.twinax, self.data = None, None                # an EVE server holds no twinax data of its own
        else:                                              # an extracted backup: its own top-level folders
            self.disk = False
            self.base, self.labs_root, self.addons, self.tmp, self.html = None, "/labs", "/addons", "/tmp", None
            # twinax's own backups hold its data under twinax-data/ (backup.py): its rights file was looked for under
            # data/ only, never found, and every account came as an administrator (Duet's round 3, E3-N4)
            self.twinax, self.data = None, "/twinax-data" if self.src.isdir("/twinax-data") else "/data"
        self.users, self.pod_user = {}, {}
        self.lab_nodes, self.lab_by_id = {}, collections.defaultdict(list)
        self.used_images, self.used_icons, self.used_qemu = collections.Counter(), collections.Counter(), collections.Counter()
        self.consoles, self.pnet_use = collections.Counter(), collections.defaultdict(list)
        self.running_said = False

    # ------------------------------------------------------------------ run
    def run(self):
        g = lambda section, fn, *a: guarded(self.ctx, section, fn, *a)
        tops = [p for p in (self.labs_root, self.addons, self.tmp, self.data) if p] + [*((self.twinax + "/backups",) if self.twinax else ()),
                *(HIDING if self.disk else ()), f"/var/lib/mysql/{self.db_name}"]
        for p in tops:
            self.src.top(p)
        self.src.empty_mounts(tops)
        g("accounts", self.accounts)
        g("labs", self.labs)
        g("images", self.images)
        g("device disks", self.device_disks)
        if self.disk:
            g("device disks of the server's own builder", self.twinax_disks)
        g("templates and icons", self.definitions)
        g("settings", self.settings)
        g("host networks", self.hostnet)
        g("containers", common.docker_state, self.ctx, "/var/lib/docker", self.container_rule)
        g("earlier twinax data", self.twinax_data)
        g("platform files", self.platform_code)
        if self.disk:
            g("files nobody recognised", self.ctx.report_unclaimed, self.base)
            self.ctx.claim_tree(self.base)
            g("owner files", common.owner_files, self.ctx, ["/opt", "/srv"])
        else:
            g("files nobody recognised", self.ctx.report_unclaimed, "/")

    # ------------------------------------------------------------------ accounts
    def dumps(self):
        """mysqldump files the user (or a twinax backup) left: the newest one holding this platform's tables."""
        cands = []
        for d in ("/", "/root", "/var/backups"):
            for f in self.src.listdir(d):
                if f.endswith(".sql"):
                    cands.append(Source.join(d, f))
        found = []
        for p in cands:
            tables = common.sql_dump(self.src, p)
            if tables is None:
                self.plan.warn(f"{p} is too big to read while listing; if it holds the accounts, the copy step reads it")
            elif "users" in tables and self.db_marker not in tables and not set(self.MARKERS) & set(tables) \
                    and self.db_name not in os.path.basename(p):
                # a `users` table alone, in a dump not named after the platform's database, is any program's (a shop's,
                # a wiki's): never taken for the platform's accounts, whose rows would become administrators (E3-07)
                self.plan.warn(f"{p} has a users table but none of the platform's own tables: not read as its accounts")
            elif "users" in tables:
                try:
                    mtime = self.src.stat(p).st_mtime
                except OSError:
                    mtime = 0
                found.append((self.db_marker in tables, mtime, p, tables))
        if self.src.isdir(f"/var/lib/mysql/{self.db_name}"):    # its own database is here: another platform's dump (its
            others = set(self.MARKERS) - {self.db_marker}      # marker table, not this one's) is never its accounts
            found = [f for f in found if f[0] or not others & set(f[3])]       # (review 12-11 round 6, item 2)
        found.sort(key=lambda x: x[:3], reverse=True)
        return found[0][2:] if found else (None, None)

    def db_dirs(self):
        """The old server's database folder: its own platform's when the disk has it, and then only that one (a failed
        read of it never falls through to another platform's tables: review 12-11 round 5, item 2); else the other's."""
        own = f"/var/lib/mysql/{self.db_name}"
        if self.src.isdir(own):
            return [own]
        return [d for d in ("/var/lib/mysql/eve_ng_db", "/var/lib/mysql/pnetlab_db") if d != own and self.src.isdir(d)]

    def accounts(self):
        path, tables = self.dumps()
        if path is None:
            for d in self.db_dirs():
                if self.src.isdir(d):
                    self.ctx.tree("accounts", "database-files", d, secret_file=True)      # password hashes inside
                    db = d.rsplit("/", 1)[1]
                    if self.raw_db(d, db):
                        return
            return
        self.ctx.claim(path)
        for d in self.db_dirs():
            if not self.src.isdir(d):
                continue
            late = self._newest(d) - self._newest(path)
            if 0 < late <= self.DB_SLACK_S:          # a dump taken as the advice says: InnoDB flushes its pages after it
                self.plan.warn(f"{d} changed up to {int(late)} s after {path} (the server's own writes after a dump): the "
                               f"dump is read; an account made in those seconds would not be in it")
            if late > self.DB_SLACK_S:
                # a dump left weeks ago: accounts made since are only in the files (review 12-11 item 8)
                self.ctx.tree("accounts", "database-files", d, secret_file=True)
                if self.ctx.raw_db:
                    if self.raw_db(d, d.rsplit("/", 1)[1], older=path):
                        return                       # the files' accounts; the dump's would be older ones
                else:
                    self.plan.warn(f"{path} is older than the database's own files ({d}): accounts made since are not "
                                   f"in it; the copy (--do) reads the files")
        cut = sorted(t for t, v in tables.items() if v.get("truncated"))
        if cut:
            self.plan.warn(f"{path} ends in the middle of a row ({', '.join(cut)}): the rows before it are read, the "
                           f"last one is not")
        self.read_tables(path, tables)

    def _newest(self, path):
        """The last change under a source path (a file, or the newest file of a folder); 0 when unreadable."""
        try:
            host = self.src.host(path)
            if not os.path.isdir(host):
                return os.lstat(host).st_mtime
            return max((os.lstat(os.path.join(t, f)).st_mtime for t, _, fs in os.walk(host) for f in fs), default=0)
        except OSError:
            return 0

    def raw_db(self, d, db, older=None):
        """The database's own files (`d`), no dump beside them (or only an `older` one): read through a private server of
        their version when the copy step gives one (rawdb.py), else said. -> True when its tables were read."""
        # what a failed read leaves: nothing, or the older dump's accounts (review 12-11 round 3, item 3)
        left = f"; the accounts come from the older {older}: those made after it are not here" if older else ""
        gone = (f"the accounts come from the older {older}, those made after it do not" if older
                else "they do not come")
        how = (f"on the old server run: mysqldump --defaults-file=/etc/mysql/debian.cnf --complete-insert --databases "
               f"{db} > /root/{db}.sql, then move again")
        if not self.ctx.raw_db:
            self.plan.warn(f"the accounts and the running labs' sessions are inside the database's own files ({d}) and no "
                           f"dump was found: the copy (--do) reads them through a private database server of their version; "
                           f"this list has none of them, nor which run each device's saved state belongs to. Or {how}")
            return False
        try:
            tables = common.sql_tables(self.ctx.raw_db(self.src.host(os.path.dirname(d)), db))
        except Exception as e:                       # rawdb.RawDbError says why; anything else too, never a stopped copy
            self.plan.accounts_unread.append(f"{d}: {e}{left}")    # the copy ends in error (review 12-11 round 2, item 1)
            self.plan.warn(f"the accounts and the running labs' sessions in {d} could not be read ({e}): {gone}, "
                           f"nor which run each device's saved state belongs to; {how}")
            return False
        if not tables.get("users", {}).get("rows"):          # it always holds its admin: the read went wrong (round 3, item 2)
            self.plan.accounts_unread.append(f"{d}: read, but no account in it{left}")
            self.plan.warn(f"{d} was read but holds no account: nothing of it comes{' (' + gone + ')' if older else ''}; {how}")
            return False
        self.read_tables(d, tables)
        return True

    def read_tables(self, path, tables):
        pods = {r.get("username"): r for r in tables.get("pods", {}).get("rows", [])}
        for r in tables.get("pods", {}).get("rows", []):
            info = {"pod": r.get("id"), "username": r.get("username"), "lab_id": r.get("lab_id"),
                    "expiration": r.get("expiration")}
            self.pod_user[r.get("id")] = r.get("username")
            self.plan.add("pods", Item("pod", f"pod {r.get('id')}", path, 0, hash_of(info), info))
        for r in tables["users"]["rows"]:
            name = r.get("username")
            pod = (pods.get(name) or {}).get("id")
            info = {"username": name, "email": r.get("email"), "name": r.get("name"), "role": r.get("role"),
                    "folder": r.get("folder"), "expiration": r.get("expiration"), "html5": r.get("html5"),
                    "pod": pod, "hash_kind": common.hash_kind(r.get("password"))}
            self.add_account(path, r, info)
        h5 = tables.get("html5", {}).get("rows", [])
        if h5:
            self.plan.cannot(f"html5 console tokens ({len(h5)})", "browser console tokens of the platform's Guacamole "
                             "are made per session; twinax opens its own consoles, nothing to carry", path)

    def add_account(self, path, row, info):
        public, secret = common.split_secret(row, ACCOUNT_SECRETS)
        self.users[common.scalar(info["username"])] = info
        self.plan.add("accounts", Item("account", str(info["username"]), path, 0, hash_of(public), info, secret))

    # ------------------------------------------------------------------ labs
    def labs(self):
        for f in self.src.walk(self.labs_root):
            folder = os.path.dirname(f[len(self.labs_root):]) or "/"
            try:
                if not is_lab(self.src, f):
                    self.ctx.file("labs", "attachment", f, info={"folder": folder})
                    continue
                root = labstore.parse(self.src.read_bytes(f), f).tree.getroot()
            except (OSError, ValueError):
                self.unreadable(f, folder)
                continue
            try:
                self.lab(f, folder, root)
            except Exception:                              # a lab of an unexpected shape: carried as a file, named
                if self.ctx.is_claimed(f):
                    self.plan.warn(f"{f}: part of this lab could not be read; the file itself is carried")
                else:
                    self.unreadable(f, folder)
        for lid, paths in self.lab_by_id.items():
            if len(paths) > 1:
                self.plan.warn(f"lab id {lid} is used by {len(paths)} files ({', '.join(paths)}): the first keeps "
                               f"it and the devices' disks, each other one becomes a lab of its own")

    def unreadable(self, f, folder):
        self.ctx.file("labs", "unreadable-lab", f, info={"folder": folder})
        self.plan.cannot(os.path.basename(f), "not a readable lab file (damaged, or locked by the platform's "
                         "store): the file itself is carried, its devices and cables cannot be read", f)

    def lab(self, f, folder, root):
        lid = root.get("id")
        nodes = {}
        for n in root.iterfind("topology/nodes/node"):
            nid = as_int(n.get("id") or 0)
            a = dict(n.attrib)
            nodes[nid] = a
            typ, img = a.get("type"), a.get("image") or ""
            if img:
                self.used_images[(typ, img)] += 1
                if typ == "docker":
                    self.plan.lab_images.add(img)
            if a.get("icon"):
                self.used_icons[a["icon"]] += 1
            if typ == "qemu" and a.get("qemu_version"):
                self.used_qemu[a["qemu_version"]] += 1
            self.consoles[a.get("console") or "default"] += 1
        nets = root.findall("topology/networks/network")
        for n in nets:
            if re.fullmatch(r"pnet\d+", n.get("type") or ""):
                self.pnet_use[n.get("type")].append({"lab": f, "network": as_int(n.get("id") or 0)})
        self.lab_nodes[f] = nodes
        if lid:
            self.lab_by_id[lid].append(f)
        pics = root.findall("objects/pictures/picture")
        cfgs = root.findall("objects/configs/config")
        info = {"id": lid, "name": root.get("name"), "version": root.get("version"), "author": root.get("author"),
                "description": root.findtext("description"), "folder": folder, "nodes": len(nodes),
                "networks": len(nets), "texts": len(root.findall("objects/textobjects/textobject")),
                "pictures": len(pics), "configs": len(cfgs), "lock": root.get("lock"),
                "scripttimeout": root.get("scripttimeout"), "trash": folder.startswith("/Trash"),
                "extra_attrs": {k: v for k, v in root.attrib.items() if k not in LAB_ATTRS}}
        self.ctx.file("labs", "lab", f, info=info)
        for p in pics:
            data = _b64(p.findtext("data"))
            pinfo = {"lab": f, "lab_id": lid, "id": p.get("id"), "type": p.get("type"), "width": p.get("width"),
                     "height": p.get("height"), "has_map": bool((p.findtext("map") or "").strip())}
            self.plan.add("labs", Item("picture", p.get("name") or f"picture {p.get('id')}", f"{f}#picture/{p.get('id')}",
                                       len(data), hashlib.sha256(data).hexdigest(), pinfo))
        for c in cfgs:
            data = _b64(c.text)
            nid = as_int(c.get("id") or 0)
            node = nodes.get(nid, {})
            cinfo = {"lab": f, "lab_id": lid, "node": nid, "node_name": node.get("name"),
                     "boot_from_config": node.get("config") == "1"}
            self.plan.add("configs", Item("startup-config", f"{node.get('name') or nid}: saved config",
                                          f"{f}#config/{c.get('id')}", len(data), hashlib.sha256(data).hexdigest(), cinfo))

    def lab_of(self, lab_id):
        paths = self.lab_by_id.get(lab_id) or []
        return paths[0] if paths else None

    # ------------------------------------------------------------------ images and the IOL licence
    def images(self):
        q = Source.join(self.addons, "qemu")
        for folder in self.src.listdir(q):
            for f in self.src.walk(Source.join(q, folder)):
                info = {"folder": folder, "used_by": self.used_images[("qemu", folder)]}
                qi = common.qcow2_info(self.src, f)
                if qi and qi["backing"]:
                    info["backing"] = qi["backing"]
                self.ctx.file("images", "qemu", f, info=info)
        for f in self.src.walk(Source.join(self.addons, "iol/bin")):
            name = os.path.basename(f)
            if name == "iourc":
                self.ctx.file("licences", "iourc", f, info={"for": "IOL"}, secret_file=True)
            elif name.endswith((".bin", ".iol")) or self._elf(f):
                self.ctx.file("images", "iol", f, info={"used_by": self.used_images[("iol", name)]})
        for f in self.src.walk(Source.join(self.addons, "iol/lib")):
            self.ctx.file("images", "iol-lib", f)
        for f in self.src.walk(Source.join(self.addons, "dynamips")):
            name = os.path.basename(f)
            if name.endswith((".image", ".bin")):
                self.ctx.file("images", "dynamips", f, info={"used_by": self.used_images[("dynamips", name)]})
        for (typ, img), n in sorted(self.used_images.items(), key=str):      # a node may lack a type
            if typ == "qemu":
                try:                                  # a folder with a disk in it: EVE's own failed pull leaves it empty (G5)
                    ok = any(imagepaths.DISK_NAME.match(f) for f in self.src.listdir(Source.join(q, img)))
                except OSError:
                    ok = False
            elif typ == "iol":
                ok = self.src.isfile(Source.join(self.addons, "iol/bin", img))
            elif typ == "dynamips":
                ok = self.src.isfile(Source.join(self.addons, "dynamips", img))
            else:
                continue
            if not ok:
                self.plan.warn(f"{n} device(s) use the {typ} image {img}, which is not in this source: they cannot "
                               f"start until that image is added")

    def _elf(self, path):
        try:
            return self.src.read_bytes(path, 4) == b"\x7fELF"
        except OSError:
            return False

    # ------------------------------------------------------------------ device disks
    def device_disks(self):
        for pod in self.src.listdir(self.tmp):
            if not _number(pod):
                continue
            for lab_id in self.src.listdir(Source.join(self.tmp, pod)):
                lab = self.lab_of(lab_id)
                if lab is None:
                    self.plan.warn(f"{Source.join(self.tmp, pod, lab_id)}: device disks of a lab that is no longer "
                                   f"on the server (id {lab_id}); carried as they are")
                for node in self.src.listdir(Source.join(self.tmp, pod, lab_id)):
                    if not _number(node):
                        continue
                    n = (self.lab_nodes.get(lab) or {}).get(int(node), {})
                    info = {"pod": int(pod), "lab_id": lab_id, "node": int(node), "lab": lab, "node_name": n.get("name"),
                            "node_type": n.get("type"), "image": n.get("image"), "user": self.pod_user.get(int(pod))}
                    self.node_folder(Source.join(self.tmp, pod, lab_id, node), info)

    def twinax_disks(self):
        """The devices the old server ran with its own builder (twinax's agent on the EVE machine: FRR, Linux hosts, the
        services, gated vIOS/VPCS...): /var/lib/twinax-agent/labs/<lab id>/<node>/ in the very layout this version's agent
        keeps, so each folder comes whole, its markers too (.day0-done: no second day-0), as run "twinax" (the newest run
        of a device wins, as between pods); their console records from /var/lib/twinax-console (audit 12-13, E3-12: none
        of it was read, every such device booted blank and the run said nothing)."""
        root = TWINAX_LABS
        for lab_id in self.src.listdir(root) if self.src.isdir(root) else []:
            lab = self.lab_of(lab_id)
            if lab is None:
                self.plan.warn(f"{Source.join(root, lab_id)}: device disks of a lab that is no longer on the server "
                               f"(id {lab_id}); carried as they are")
            for node in self.src.listdir(Source.join(root, lab_id)):
                folder = Source.join(root, lab_id, node)
                if not _number(node) or not self.src.isdir(folder):
                    continue
                n = (self.lab_nodes.get(lab) or {}).get(int(node), {})
                info = {"run": "twinax", "lab_id": lab_id, "node": int(node), "lab": lab, "node_name": n.get("name"),
                        "node_type": n.get("type"), "image": n.get("image"), "folder": folder}
                for e in self.src.listdir(folder):
                    p = Source.join(folder, e)
                    if e in TWINAX_RUNTIME or e.endswith((".sock", ".pid", ".part", ".tmp")):
                        self.ctx.skip(p, "runtime file of the old agent: this one makes its own", tree=self.src.isdir(p))
                    elif e == "upper" and self.src.isdir(p):      # a container's own layer: copied whole (whiteouts, links)
                        self.ctx.tree("device_disks", "layer", p, info={**info, "writable_layer": p})
                    elif self.src.isdir(p):
                        for f in self.src.walk(p):
                            self.ctx.file("device_disks", "twinax-file", f, info=info)
                    elif self.src.islink(p) and not self.src.exists(p):   # a link whose target is gone (an unmounted disk):
                        self.src.folder_links.add(p)                      # named under unknown by scan(), as walk() does
                    elif not self.src.isfile(p):                  # the agent's `go` pipe (Duet VM check): walk() skips these too
                        self.ctx.skip(p, common.SPECIAL_REASON)
                    elif e.lower().endswith(DISK_EXT):
                        common.overlay(self.ctx, p, info=info, image_roots=[Source.join(self.addons, "qemu")])
                    else:
                        self.ctx.file("device_disks", "twinax-file", p, info=info)
        if self.src.isdir(TWINAX_CONSOLE):
            for f in self.src.walk(TWINAX_CONSOLE):
                self.ctx.file("console_records", "console-record", f, info={"folder": TWINAX_CONSOLE})

    def node_folder(self, folder, info):
        info = {**info, "folder": folder}                    # a file's place in its node folder, on either layout (agy 2)
        for f in self.src.walk(folder):
            self.node_file(f, info)

    def node_file(self, f, info):
        name = os.path.basename(f)
        roots = [Source.join(self.addons, "qemu")]
        if name in MARKERS or name.endswith((".pid", ".sock", ".log")) or name == "wrapper.txt":
            self.ctx.skip(f, "runtime marker of the platform's builder: twinax makes its own")
            if (name in (".lock", ".running", ".started") or name.endswith(".pid")) and not self.running_said:
                self.running_said = True                   # a device ran, or still runs: its disks move while copied (E3-16)
                self.plan.warn(f"{os.path.dirname(f)} holds the mark of a running device: stop every lab on the old server "
                               "(or copy from its disk while it is off) before the final copy, or the disks come torn")
        elif name == "iourc":
            self.ctx.skip(f, "a copy of the IOL licence, carried once with the images")
        elif name.lower().endswith(DISK_EXT):
            common.overlay(self.ctx, f, info=info, image_roots=roots)
        elif name.startswith("nvram") or name.endswith("_nvram"):
            self.ctx.file("device_disks", "nvram", f, info=info)
        elif name.startswith("vlan.dat"):
            self.ctx.file("device_disks", "vlan-db", f, info=info)
        elif FLASH.match(name):
            self.ctx.file("device_disks", "flash", f, info=info)
        elif name in ("startup-config", "startup.vpc", "config.txt") or name.endswith(".cfg"):
            self.ctx.file("configs", "node-config", f, info=info)

    # ------------------------------------------------------------------ templates, icons
    def definitions(self):
        if not self.html:
            return
        custom_file = Source.join(self.html, "includes/custom_templates.yml")
        custom = []
        if self.src.isfile(custom_file):
            try:                                           # twinax's own reader: a master has no PyYAML (D1-03: there,
                from labyaml.yamlsub import loads          # no custom template was ever found)
                doc = loads(self.src.read_text(custom_file, "") or "") or {}
                custom = [str(t.get("name")) for t in doc.get("custom_templates") or [] if isinstance(t, dict)]
            except Exception as e:                         # a broken file is still carried
                self.plan.warn(f"{custom_file} could not be read ({e}): templates twinax edited there are still found")
            self.ctx.file("definitions", "custom-template-list", custom_file, info={"names": custom})
        tdir = Source.join(self.html, "templates")
        for vendor in self.src.listdir(tdir):
            for f in self.src.walk(Source.join(tdir, vendor)):
                name = os.path.basename(f)
                if name.endswith(".twinax-original"):
                    self.ctx.skip(f, "twinax's own copy of a template it edited (the edited one is carried)")
                    continue
                if not name.endswith((".yml", ".yaml")):
                    continue
                t = name.rsplit(".", 1)[0]
                self.ctx.file("definitions", "template", f, info={
                    "vendor": vendor, "template": t,
                    "custom": t in custom or self.src.exists(f + ".twinax-original")})
        idir = Source.join(self.html, "images/icons")
        for f in self.src.walk(idir):
            self.ctx.file("definitions", "icon", f, info={"used_by": self.used_icons[os.path.basename(f)]})
        for icon, n in sorted(self.used_icons.items()):
            if not self.src.isfile(Source.join(idir, icon)):
                self.plan.warn(f"the icon {icon} is used by {n} device(s) but is not on the server: twinax shows its "
                               f"own symbol for them")

    # ------------------------------------------------------------------ settings and host
    def settings(self):
        if self.base and self.src.isfile(Source.join(self.base, "platform")):
            vendor = (self.src.read_text(Source.join(self.base, "platform"), "") or "").strip()
            self.ctx.file("settings", "cpu-vendor", Source.join(self.base, "platform"), info={"vendor": vendor})
        have = set()
        for d in self.src.listdir("/opt") if self.disk else []:
            if d.startswith("qemu-") and self.src.isdir(Source.join("/opt", d)):
                v = d[5:]
                have.add(v)
                info = {"version": v, "used_by": self.used_qemu[v]}
                self.plan.add("settings", Item("qemu-version", f"QEMU {v}", Source.join("/opt", d), 0, hash_of(info), info))
                self.ctx.skip(Source.join("/opt", d), "the platform's QEMU build: twinax runs its own QEMU and keeps "
                                                       "the version each device asked for", tree=True)
        for v, n in sorted(self.used_qemu.items()):
            if self.disk and v not in have:
                self.plan.warn(f"{n} device(s) ask for QEMU {v}, which this server does not have")
        if self.consoles:
            info = dict(self.consoles)
            self.plan.add("settings", Item("console-types", "console types in use", None, 0, hash_of(info), info))
        if self.disk:
            common.host_setup(self.ctx)

    def hostnet(self):
        if not self.disk:
            return
        common.host_network(self.ctx, ("pnet",))
        bridges = {i.name: i for i in self.plan.hostnet if i.kind == "bridge"}
        for name, uses in sorted(self.pnet_use.items()):
            if name in bridges:
                bridges[name].info["used_by"] = uses
            else:
                self.plan.warn(f"{len(uses)} lab network(s) reach {name}, which this server's network settings do not "
                               f"define: they become private networks unless a card is chosen")

    def container_rule(self, name, cid):
        m = EVE_CTR.match(name)
        return {"lab_id": m.group(1), "pod": int(m.group(2)), "node": int(m.group(3)),
                "lab": self.lab_of(m.group(1))} if m else None

    # ------------------------------------------------------------------ an earlier twinax install, platform code
    def twinax_data(self):
        if not self.data or not self.src.isdir(self.data):
            return
        for e in self.src.listdir(self.data):
            p = Source.join(self.data, e)
            if e == "captures" and self.src.isdir(p):
                for f in self.src.walk(p):
                    self.ctx.file("captures", "capture", f, info={"rel": os.path.relpath(f, p)})
            elif self.src.isdir(p):
                self.ctx.tree("owner_files", "twinax-data", p)
                if e == "offsite":                         # its key is in no backup (backup.never_packed): carried apart
                    for k in ("id_ed25519", "id_ed25519.pub"):
                        if self.src.isfile(Source.join(p, k)):
                            self.ctx.file("owner_files", "offsite-key", Source.join(p, k), secret_file=True)
            else:
                self.ctx.file("owner_files", "twinax-data", p)
        if self.twinax:
            for f in self.src.walk(Source.join(self.twinax, "backups")):
                self.ctx.file("owner_files", "backup", f, info={"format": "eve-backup"})
            self.ctx.skip(self.twinax, "twinax program files of the earlier install: the new install has its own",
                          tree=True)

    def platform_code(self):
        if not self.disk:
            return
        for sub, why in (("wrappers", PLATFORM_CODE), ("scripts", PLATFORM_CODE), ("data/Logs", "the platform's logs"),
                         ("html", PLATFORM_CODE)):
            p = Source.join(self.base, sub)
            if self.src.exists(p):
                self.ctx.skip(p, why, tree=True)
        for d in ("/opt/vpcsu", "/opt/ovf"):
            if self.src.exists(d):
                self.ctx.skip(d, PLATFORM_CODE, tree=True)
        for f in ("LICENSE", "README.md", "VERSION"):
            p = Source.join(self.base, f)
            if self.src.isfile(p):
                self.ctx.skip(p, PLATFORM_CODE)


def _b64(text):
    try:
        return base64.b64decode((text or "").strip(), validate=False)
    except (binascii.Error, ValueError):
        return (text or "").encode()

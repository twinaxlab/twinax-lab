"""GNS3: what a machine's disk, or one project folder, holds, as a Plan. From GNS3's public docs and file formats only
(the `.gns3` JSON schema, revision 9 = GNS3 2.2; the sample `gns3_server.conf`; the controller and template API docs).

- settings: `~/.config/GNS3/<version>/gns3_server.conf` (INI: [Server] paths, ports, auth, allowed_interfaces,
  default_nat_interface; [Qemu], [IOU] iourc_path, [Dynamips], ...), `gns3_controller.conf` (JSON: computes, templates,
  gns3vm, iou_license), `gns3_gui.conf` (desktop client; older versions also keep templates and remote servers there);
  GNS3 3.x keeps users, groups, roles, templates and computes in `gns3_controller.db` (SQLite, read read-only).
- data: `~/GNS3/{images/{QEMU,IOU,IOS},projects,appliances,symbols,configs}` (or the paths the settings name; the GNS3
  VM uses /opt/gns3). Images may have a `<name>.md5sum` beside them.
- a project: `<name>.gns3` + `project-files/<emulator>/<node id>/...` (QEMU overlays naming their base image, IOU NVRAM
  and VLAN database, Dynamips NVRAM and configs, VPCS scripts, Docker volumes), `project-files/captures/`, and
  `snapshots/*.gns3project` (zip).
"""
import collections, configparser, os, re, sqlite3, urllib.parse, zipfile

from . import common
from .common import Item, Source, as_dict, as_list, guarded, hash_of, scalar, split_secret

CFG_BASES = ("/root/.config/GNS3", "/etc/xdg/GNS3")
DATA_KEYS = ("images_path", "projects_path", "appliances_path", "symbols_path", "configs_path")
IMG_KIND = {"QEMU": "qemu", "IOU": "iou", "IOS": "dynamips", "DOCKER": "docker"}
DISK_EXT = (".qcow2", ".qcow", ".img", ".vmdk", ".raw", ".vdi", ".iso", ".fd")
CANNOT = {
    "traceng": "TraceNG is a Windows-only program with no twinax counterpart",
}
VM_MISSING = "runs inside {}, outside the project, and its machine file or one of its disks is not in this source: scan " \
             "the machine that ran it too, so its disks can be converted to a QEMU image"
SECRET_KEYS = {"password", "certkey", "hashed_password"}
# Dynamips slots as twinax keeps them (agent/dynrun.py): an interface is 16 * slot + port; a WIC bay n is slot 8 + n
PORTS_PER_SLOT, WIC_SLOT = 16, 8
IMAGE_KEYS = ("hda_disk_image", "hdb_disk_image", "hdc_disk_image", "hdd_disk_image", "cdrom_image", "bios_image", "initrd",
              "kernel_image", "path", "image")


def nodes_of(topo):
    """The devices of a project: only the entries that are objects (a damaged or hostile file may hold anything)."""
    return [n for n in as_list(as_dict(as_dict(topo).get("topology")).get("nodes")) if isinstance(n, dict)]


def variables(topo):
    """A project's variable names (public) and their values (secret: they often hold passwords or keys)."""
    names, values = [], {}
    for v in as_list(as_dict(topo).get("variables")):
        if isinstance(v, dict):
            names.append(str(v.get("name")))
            if v.get("value") not in (None, ""):
                values[str(v.get("name"))] = v.get("value")
    return names, values


def dynamips_slots(props):
    """A GNS3 Dynamips router's modules as twinax's slots: `slot<n>` stays slot n, WIC bay `wic<n>` becomes slot 8 + n."""
    out = {}
    for k, v in as_dict(props).items():
        m = re.fullmatch(r"(slot|wic)(\d+)", str(k))
        v = scalar(v)
        if m and v:
            out[str(int(m.group(2)) + (WIC_SLOT if m.group(1) == "wic" else 0))] = str(v)
    return out


def dynamips_iface(adapter, port):
    """twinax's interface number for GNS3's (adapter, port) of a Dynamips router. GNS3 puts a WIC's ports on adapter 0
    from port 16 * (bay + 1), as Dynamips does; twinax keeps bay n as slot 8 + n."""
    adapter, port = int(adapter), int(port)
    if adapter == 0 and port >= PORTS_PER_SLOT:
        bay, port = divmod(port, PORTS_PER_SLOT)
        adapter = WIC_SLOT + bay - 1
    return PORTS_PER_SLOT * adapter + port


def dynamips_routers(nodes, links):
    """Each Dynamips router of a project: its platform, its slots and its cabled ports in twinax's numbering."""
    out = {}
    for nid, n in nodes.items():
        if scalar(n.get("node_type")) == "dynamips":
            p = as_dict(n.get("properties"))
            out[nid] = {"name": scalar(n.get("name")), "platform": scalar(p.get("platform")), "slots": dynamips_slots(p),
                        "ifaces": {}}
    for link in links:
        for end in as_list(as_dict(link).get("nodes")):
            end = as_dict(end)
            r = out.get(scalar(end.get("node_id")))
            try:
                a, pt = int(scalar(end.get("adapter_number"))), int(scalar(end.get("port_number")))
            except (TypeError, ValueError):
                continue
            if r is not None and a >= 0 and pt >= 0:
                r["ifaces"][f"{a}/{pt}"] = dynamips_iface(a, pt)
    return out


def builtin_switch(n):
    """A GNS3 Ethernet, Frame Relay or ATM switch as twinax's built-in switch of that kind (l6f_switches): its type, name,
    port count and its table in twinax's own syntax, checked by twinax's own parser. -> (dict, None) or (None, reason).
    Port numbers stay GNS3's, so the project's cables still name the same ports."""
    import l6f_switches as sw
    typ, p = scalar(n.get("node_type")), as_dict(n.get("properties"))
    try:
        if typ == "ethernet_switch":
            ports = [m for m in as_list(p.get("ports_mapping")) if isinstance(m, dict)]
            count = max([int(scalar(m.get("port_number"))) + 1 for m in ports] or [sw.INFO["ethswitch"]["ports"]])
            if count > sw.MAX_PORTS:                        # before any table of that many ports is built (E3-13: a port
                return None, f"it has {count} ports; a twinax switch has at most {sw.MAX_PORTS}"   # number of 10**9 filled the memory)
            rows = []
            for m in ports:
                mode, vlan = str(scalar(m.get("type")) or "access"), scalar(m.get("vlan"))
                vlan = 1 if vlan in (None, "") else vlan
                if mode == "access" and str(vlan) == "1":
                    continue
                rows.append(f"{int(scalar(m.get('port_number')))}=" + (f"trunk native {vlan}" if mode == "dot1q" else f"{mode} {vlan}"))
            out = {"type": "ethswitch", "ethernet": count, "switchports": sw.format_switchports(sw.parse_switchports("; ".join(rows), count))}
        else:
            kind, key, parse, fmt = {"frame_relay_switch": ("frswitch", "dlcis", sw.parse_dlcis, sw.format_dlcis),
                                     "atm_switch": ("atmswitch", "vcs", sw.parse_vcs, sw.format_vcs)}[typ]
            maps = [(str(scalar(a)), str(scalar(b))) for a, b in as_dict(p.get("mappings")).items()]
            count = max([int(x.split(":")[0]) + 1 for pair in maps for x in pair] + [sw.INFO[kind]["ports"]])
            if count > sw.MAX_PORTS:                        # before any table of that many ports is built (E3-13: a port
                return None, f"it has {count} ports; a twinax switch has at most {sw.MAX_PORTS}"   # number of 10**9 filled the memory)
            out = {"type": kind, "serial": count, key: fmt(parse("; ".join(f"{a}={b}" for a, b in maps), count))}
    except sw.Bad as e:
        return None, str(e)
    except (TypeError, ValueError, AttributeError) as e:
        return None, f"its settings could not be read ({e})"
    return {"name": scalar(n.get("name")), **out}, None


def looks_like(src):
    if any(src.isfile(Source.join("/", f)) for f in src.listdir("/") if f.endswith(".gns3")):
        return True
    if src.isdir("/opt/gns3/projects") or any(src.isdir(b) for b in CFG_BASES):
        return True
    return any(src.isdir(Source.join("/home", u, ".config/GNS3")) or src.isdir(Source.join("/home", u, "GNS3/projects"))
               for u in src.listdir("/home"))


def read(ctx):
    Gns3Reader(ctx).run()


class Gns3Reader:
    def __init__(self, ctx):
        self.ctx, self.src, self.plan = ctx, ctx.src, ctx.plan
        self.dirs = {k: [] for k in DATA_KEYS}
        self.nat_if = None
        self.projects = []                         # (folder, file, topology dict)
        self.used = collections.Counter()
        self.consoles = collections.Counter()
        self.containers = {}                       # container id -> {project, node_name, node_id}

    def run(self):
        g = lambda section, fn, *a: guarded(self.ctx, section, fn, *a)
        g("GNS3 settings", self.configs)
        g("projects", self.find_projects)
        g("images", self.images)
        g("appliances", self.folder_defs, "appliances_path", "appliance")
        g("symbols", self.folder_defs, "symbols_path", "symbol")
        g("base configs", self.folder_defs, "configs_path", "base-config")
        for folder, f, topo in self.projects:
            g(f"project {f}", self.project_or_file, folder, f, topo)
        if self.consoles:
            info = {str(k): v for k, v in self.consoles.items()}
            self.plan.add("settings", Item("console-types", "console types in use", None, 0, hash_of(info), info))
        g("host networks", common.host_network, self.ctx)
        g("host settings", common.host_setup, self.ctx)
        g("containers", common.docker_state, self.ctx, "/var/lib/docker", lambda name, cid: self.containers.get(cid))
        g("owner files", common.owner_files, self.ctx, ["/srv"])

    # ------------------------------------------------------------------ settings files
    def cfg_dirs(self):
        bases = [Source.join("/home", u, ".config/GNS3") for u in self.src.listdir("/home")] + list(CFG_BASES)
        out = []
        for b in bases:
            if not self.src.isdir(b):
                continue
            home = b[:-len("/.config/GNS3")] if b.endswith("/.config/GNS3") else None
            out.append((b, home))
            out += [(Source.join(b, v), home) for v in self.src.listdir(b) if self.src.isdir(Source.join(b, v))]
        return out

    def configs(self):
        homes = set()
        for d, home in self.cfg_dirs():
            homes.add(home)
            self.server_conf(Source.join(d, "gns3_server.conf"), home)
            self.controller_conf(Source.join(d, "gns3_controller.conf"))
            self.gui_conf(Source.join(d, "gns3_gui.conf"))
            self.controller_db(Source.join(d, "gns3_controller.db"))
        for home in sorted(h for h in homes | {Source.join("/home", u) for u in self.src.listdir("/home")} if h):
            for k in DATA_KEYS:                          # the defaults, when the settings do not name a folder
                p = Source.join(home, "GNS3", k[:-len("_path")])
                if self.src.isdir(p) and p not in self.dirs[k]:
                    self.dirs[k].append(p)
            iourc = Source.join(home, ".iourc")
            if self.src.isfile(iourc) and not self.ctx.is_claimed(iourc):
                self.ctx.file("licences", "iourc", iourc, info={"for": "IOU"}, secret_file=True)
        for k, sub in (("images_path", "images"), ("projects_path", "projects")):
            if self.src.isdir(f"/opt/gns3/{sub}") and f"/opt/gns3/{sub}" not in self.dirs[k]:
                self.dirs[k].append(f"/opt/gns3/{sub}")           # the GNS3 VM's own layout
        for b in [Source.join("/home", u, ".config/GNS3") for u in self.src.listdir("/home")] + list(CFG_BASES):
            if self.src.isdir(b):
                self.ctx.report_unclaimed(b)
                self.ctx.claim_tree(b)

    def server_conf(self, path, home):
        if not self.src.isfile(path):
            return
        self.ctx.claim(path)
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read_string(self.src.read_text(path, ""))
        except configparser.Error:
            self.ctx.file("settings", "server-settings-file", path, secret_file=True)     # it holds the password
            self.plan.warn(f"{path} could not be read as settings; the file itself is carried")
            return
        for sec in cp.sections():
            info, secret = split_secret(dict(cp.items(sec)), SECRET_KEYS)
            self.plan.add("settings", Item("server-settings", sec, path, 0, hash_of(info), info, secret))
        s = cp["Server"] if cp.has_section("Server") else {}
        for k in DATA_KEYS:
            v = (s.get(k) or "").strip().strip('"')
            if v.startswith("~") and home:
                v = home + v[1:]
            if v.startswith("/") and os.path.normpath(v) not in self.dirs[k]:
                self.dirs[k].append(os.path.normpath(v))
        if s.get("user"):
            info = {"username": s.get("user"), "enabled": str(s.get("auth", "False")).lower() == "true",
                    "hash_kind": "plaintext", "scope": "the GNS3 server's HTTP login"}
            self.plan.add("accounts", Item("server-login", s.get("user"), path, 0, hash_of(info), info,
                                           {"password": s.get("password")} if s.get("password") else {}))
        if s.get("allowed_interfaces") or s.get("default_nat_interface"):
            info = {"allowed_interfaces": [i.strip() for i in (s.get("allowed_interfaces") or "").split(",") if i.strip()],
                    "default_nat_interface": s.get("default_nat_interface")}
            self.nat_if = s.get("default_nat_interface") or self.nat_if
            self.plan.add("hostnet", Item("server-interfaces", "allowed interfaces", path, 0, hash_of(info), info))
        iou = cp["IOU"] if cp.has_section("IOU") else {}
        rc = (iou.get("iourc_path") or "").strip().strip('"')
        if rc.startswith("~") and home:
            rc = home + rc[1:]
        if rc.startswith("/") and self.src.isfile(rc) and not self.ctx.is_claimed(rc):
            self.ctx.file("licences", "iourc", rc, info={"for": "IOU", "license_check": iou.get("license_check")},
                          secret_file=True)

    def controller_conf(self, path):
        doc = self.src.read_json(path) if self.src.isfile(path) else None
        if not isinstance(doc, dict):
            return                                       # not the settings' shape: listed with the unknown files
        self.ctx.claim(path)
        for c in as_list(doc.get("computes")):
            if isinstance(c, dict):
                self.compute(path, c)
        for t in as_list(doc.get("templates")):
            if isinstance(t, dict):
                self.template(path, t)
        vm = doc.get("gns3vm")
        if vm and isinstance(vm, dict):
            info, secret = split_secret(vm, SECRET_KEYS)
            self.plan.add("remote_computes", Item("gns3-vm", f"GNS3 VM ({vm.get('vmname') or vm.get('engine')})", path, 0,
                                                  hash_of(info), info, secret))
        lic = as_dict(doc.get("iou_license"))
        if lic.get("iourc_content"):                     # the licence text is the secret: no public hash of it
            self.plan.add("licences", Item("iourc-embedded", "IOU licence (GNS3 settings)", path,
                                           len(str(lic["iourc_content"])), None,
                                           {"license_check": scalar(lic.get("license_check"))},
                                           {"iourc_content": lic["iourc_content"]}))

    def compute(self, path, c):
        public, secret = split_secret(c, SECRET_KEYS)
        info = {k: scalar(c.get(k)) for k in ("compute_id", "name", "protocol", "host", "port", "user")
                if c.get(k) is not None}
        name = c.get("name") or c.get("compute_id") or f"{c.get('host')}:{c.get('port')}"
        self.plan.add("remote_computes", Item("compute", str(name), path, 0, hash_of(public), info, secret))

    def template(self, path, t, kind="template"):
        if t.get("builtin") in (True, 1, "1"):
            return                                       # GNS3's own built-ins: twinax has its own devices
        info, secret = split_secret(t, SECRET_KEYS)
        self.plan.add("definitions", Item(kind, str(t.get("name") or t.get("template_id")), path, 0, hash_of(info), info,
                                          secret))

    def gui_conf(self, path):
        doc = self.src.read_json(path) if self.src.isfile(path) else None
        if doc is None:
            return
        doc = as_dict(doc)
        servers = [srv for srv in as_list(as_dict(doc.get("Servers")).get("remote_servers")) if isinstance(srv, dict)]
        self.ctx.file("settings", "desktop-client", path, info={"why": "the desktop client's own preferences (console "
                                                                       "commands, layout): twinax opens consoles itself"},
                      secret_file=any(split_secret(srv, SECRET_KEYS)[1] for srv in servers))
        for srv in servers:
            info, secret = split_secret(srv, SECRET_KEYS)
            self.plan.add("remote_computes", Item("remote-server", f"{srv.get('host')}:{srv.get('port')}", path, 0,
                                                  hash_of(info), info, secret))
        for sec, val in doc.items():                     # GNS3 <= 2.1 kept templates in the client's settings
            if isinstance(val, dict):
                for key in ("vms", "devices", "routers", "containers", "templates"):
                    for t in as_list(val.get(key)):
                        if isinstance(t, dict):
                            self.template(path, dict(t, template_type=t.get("template_type") or sec.lower()))

    def controller_db(self, path):
        if not self.src.isfile(path):
            return
        self.ctx.claim(path)
        uri = "file:" + urllib.parse.quote(self.src.host(path)) + "?mode=ro&immutable=1"   # never writes a journal
        try:
            con = sqlite3.connect(uri, uri=True)
        except sqlite3.Error as e:
            self.plan.warn(f"{path} could not be opened ({type(e).__name__}); the database file itself is carried")
            self.ctx.file("settings", "controller-database", path, secret_file=True)       # password hashes inside
            return
        try:
            con.row_factory = sqlite3.Row
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            rows = lambda t: [dict(r) for r in con.execute(f'SELECT * FROM "{t}"')] if t in tables else []
            for r in rows("users"):
                pw = r.get("hashed_password")
                info, _ = split_secret(r, SECRET_KEYS)
                info["hash_kind"] = common.hash_kind(pw)
                self.plan.add("accounts", Item("account", str(r.get("username")), path, 0, hash_of(info), info,
                                               {"password": pw} if pw else {}))
            for t, kind in (("user_groups", "group"), ("roles", "role"), ("acl", "access-rule"),
                            ("permissions", "access-rule"), ("resource_pools", "resource-pool")):
                for r in rows(t):
                    info, secret = split_secret(r, SECRET_KEYS)
                    self.plan.add("accounts", Item(kind, str(r.get("name") or r.get("ace_id") or r.get("path") or
                                                             next(iter(r.values()), t)), path, 0, hash_of(info), info,
                                                   secret))
            for r in rows("templates"):
                self.template(path, r)
            for r in rows("computes"):
                self.compute(path, r)
        except sqlite3.Error as e:
            self.ctx.file("settings", "controller-database", path, secret_file=True)
            self.plan.warn(f"{path} could not be read ({type(e).__name__}); the database file itself is carried")
        finally:
            con.close()

    # ------------------------------------------------------------------ data folders
    def find_projects(self):
        folders = []
        if any(f.endswith(".gns3") for f in self.src.listdir("/")):
            folders.append("/")                          # the source is one project folder
        for d in self.dirs["projects_path"]:
            for p in self.src.listdir(d):
                folders.append(Source.join(d, p))
        for folder in folders:
            files = [f for f in self.src.listdir(folder) if f.endswith(".gns3")]
            for f in files:
                path = Source.join(folder, f)
                topo = self.src.read_json(path)
                if not isinstance(topo, dict) or topo.get("type") != "topology":
                    self.ctx.file("labs", "unreadable-project", path)
                    self.plan.cannot(f, "not a readable GNS3 project file: the file itself is carried", path)
                    continue
                self.projects.append((folder, path, topo))
                for n in nodes_of(topo):
                    p = as_dict(n.get("properties"))
                    for k in IMAGE_KEYS:
                        if p.get(k) and n.get("node_type") in ("qemu", "iou", "dynamips"):
                            self.used[os.path.basename(str(p[k]))] += 1
            if folder != "/" and not files and self.src.isdir(folder):
                self.ctx.report_unclaimed(folder, "a folder in the projects folder with no project file")

    def images(self):
        md5 = {}
        for d in self.dirs["images_path"]:
            for f in self.src.walk(d):
                if f.endswith(".md5sum"):
                    self.ctx.claim(f)
                    md5[f[:-len(".md5sum")]] = (self.src.read_text(f, "") or "").strip().split(" ")[0]
            for f in self.src.walk(d):
                if f.endswith(".md5sum"):
                    continue
                rel = f[len(d):].strip("/").split("/")
                kind = IMG_KIND.get(rel[0].upper(), None) if len(rel) > 1 else None
                kind = kind or ("qemu" if f.lower().endswith(DISK_EXT) else "iou" if f.endswith((".bin", ".iol"))
                                else "dynamips" if f.endswith(".image") else "other")
                info = {"used_by": self.used[os.path.basename(f)]}
                if f in md5:
                    info["md5"] = md5[f]
                q = common.qcow2_info(self.src, f)
                if q and q["backing"]:
                    info["backing"] = q["backing"]
                self.ctx.file("images", kind, f, info=info)
            self.ctx.claim_tree(d)

    def folder_defs(self, key, kind):
        for d in self.dirs[key]:
            for f in self.src.walk(d):
                name = os.path.basename(f)
                info = {}
                if kind == "appliance":
                    doc = self.src.read_json(f) or {}
                    if not isinstance(doc, dict) or not f.endswith((".gns3a", ".gns3appliance", ".json")):
                        continue                         # left for the unknown list below
                    name = str(doc.get("name") or name)
                    info = {k: scalar(doc.get(k)) for k in ("vendor_name", "category", "product_name", "registry_version")}
                self.ctx.file("definitions", kind, f, name, info)
            self.ctx.report_unclaimed(d)
            self.ctx.claim_tree(d)

    # ------------------------------------------------------------------ one project
    def project_or_file(self, folder, path, topo):
        """One project; one of an unexpected shape is carried as a file and named, the other projects go on."""
        try:
            self.project(folder, path, topo)
        except Exception:
            if not self.ctx.is_claimed(path):
                self.ctx.file("labs", "unreadable-project", path, secret_file=True)
                self.plan.cannot(os.path.basename(path), "a GNS3 project file of an unexpected shape: the file itself "
                                 "is carried", path)
            else:
                self.plan.warn(f"{path}: part of this project could not be read; its files are carried as they are")
            self.ctx.report_unclaimed(folder)
            self.ctx.claim_tree(folder)

    def project(self, folder, path, topo):
        pname = str(scalar(topo.get("name")) or os.path.basename(path)[:-5])
        t = as_dict(topo.get("topology"))
        nodes = {scalar(n.get("node_id")): n for n in nodes_of(topo)}
        names, values = variables(topo)
        backup = path + ".backup"
        # a project's copies (its backup, its snapshots) hold the same variable values: their hashes are secret too
        secret_copies = bool(values) or bool(self.src.isfile(backup) and variables(self.src.read_json(backup))[1])
        info = {"project_id": scalar(topo.get("project_id")), "name": pname, "revision": scalar(topo.get("revision")),
                "version": scalar(topo.get("version")), "nodes": len(nodes), "links": len(as_list(t.get("links"))),
                "drawings": len(as_list(t.get("drawings"))),
                "node_types": {str(k): v for k, v in collections.Counter(scalar(n.get("node_type"))
                                                                          for n in nodes.values()).items()},
                "variables": names, "auto_start": scalar(topo.get("auto_start")),
                "computes": sorted({scalar(n.get("compute_id")) for n in nodes.values()}, key=str)}
        routers = dynamips_routers(nodes, as_list(t.get("links")))
        if routers:                                     # what an import needs to rebuild each router's modules and cables
            info["dynamips"] = routers
        switches = {}                                   # and each switch as twinax's built-in one (audit 12-08, M142)
        for nid, n in nodes.items():
            if scalar(n.get("node_type")) in ("ethernet_switch", "frame_relay_switch", "atm_switch"):
                sw, why = builtin_switch(n)
                if sw:
                    switches[nid] = sw
                else:
                    self.plan.cannot(f"{pname}: {scalar(n.get('name'))} ({scalar(n.get('node_type'))})", why)
        if switches:
            info["switches"] = switches
        self.ctx.file("labs", "project", path, info=info, secret={"variables": values} if values else None,
                      secret_file=secret_copies)
        for n in nodes.values():
            self.node(pname, folder, n)
        pf = Source.join(folder, "project-files")
        for emu in self.src.listdir(pf):
            if emu == "captures":
                for f in self.src.walk(Source.join(pf, emu)):
                    self.ctx.file("captures", "capture", f, info={"project": pname})
                continue
            for nid in self.src.listdir(Source.join(pf, emu)):
                n = nodes.get(nid) or {}
                ninfo = {"project": pname, "node_id": nid, "node_name": n.get("name"), "node_type": n.get("node_type") or emu}
                if not n:
                    self.plan.warn(f"{Source.join(pf, emu, nid)}: files of a device that is no longer in {pname}; "
                                   f"carried as they are")
                self.node_files(Source.join(pf, emu, nid), emu, ninfo)
        for f in self.src.listdir(Source.join(folder, "snapshots")):
            p = Source.join(folder, "snapshots", f)
            entries = None
            try:
                with self.src.open(p) as fh, zipfile.ZipFile(fh) as z:
                    entries = len(z.namelist())
            except (OSError, zipfile.BadZipFile, ValueError, EOFError):
                self.plan.warn(f"{p} is not a readable snapshot archive; the file itself is carried")
            self.ctx.file("labs", "snapshot", p, info={"project": pname, "entries": entries}, secret_file=secret_copies)
        for e in self.src.listdir(folder):
            p = Source.join(folder, e)
            if self.ctx.is_claimed(p) or e in ("project-files", "snapshots") or (folder == "/" and e.endswith(".gns3")):
                continue
            if e.endswith(".gns3.backup"):
                self.ctx.file("labs", "project-backup", p, info={"project": pname}, secret_file=secret_copies)
            elif e == ".gns3_lock" or e.endswith(".lock"):
                self.ctx.skip(p, "a lock of the running GNS3 server")
            elif self.src.isdir(p):
                self.ctx.tree("labs", "attachment", p, info={"project": pname})
            elif self.src.isfile(p):
                self.ctx.file("labs", "attachment", p, info={"project": pname})
        self.ctx.report_unclaimed(folder)
        self.ctx.claim_tree(folder)

    def node(self, pname, folder, n):
        typ, name, p = scalar(n.get("node_type")), scalar(n.get("name")), as_dict(n.get("properties"))
        self.consoles[scalar(n.get("console_type")) or "none"] += 1
        label = f"{pname}: {name}"
        if n.get("compute_id") not in (None, "local"):
            self.plan.warn(f"{label} runs on compute {n.get('compute_id')}: its disks are on that server; "
                           f"scan that server too to bring them")
        elif typ in ("qemu", "iou", "dynamips"):
            for k in ("hda_disk_image", "hdb_disk_image", "hdc_disk_image", "hdd_disk_image", "path", "image"):
                img = p.get(k)
                if img and not self.image_here(str(img)):
                    self.plan.warn(f"{label} uses the image {img}, which is not in this source: it cannot start until "
                                   f"that image is added")
        if typ in ("cloud", "nat"):
            ports = [{k: v for k, v in m.items() if k in ("type", "interface", "name", "port_number", "lport", "rhost", "rport")}
                     for m in as_list(p.get("ports_mapping")) if isinstance(m, dict)]
            for m in ports:
                m.setdefault("interface", None)
            info = {"project": pname, "node_id": n.get("node_id"), "ports": ports}
            if typ == "nat":
                info["interface"] = next((m["interface"] for m in ports if m.get("interface")), None) or self.nat_if or "virbr0"
            self.plan.add("hostnet", Item(typ, label, None, 0, hash_of(info), info))
        elif typ in ("virtualbox", "vmware"):
            self.vm_node(label, folder, n, typ)
        elif typ in CANNOT:
            self.plan.cannot(f"{label} ({typ})", CANNOT[typ])
        if typ == "docker" and p.get("container_id"):
            self.containers[scalar(p["container_id"])] = {"project": pname, "node_name": name,
                                                          "node_id": scalar(n.get("node_id"))}

    def vm_node(self, label, folder, n, typ):
        """A VirtualBox or VMware node: its machine file and every disk of its chain are carried (bucket images, kind
        vm-disk, info "convert": "qcow2" with the chain, top first), for the move to convert with l6g_vmdisk.convert_disk."""
        import l6g_vmdisk
        p, src = as_dict(n.get("properties")), self.src
        try:
            if typ == "vmware":
                vmx = str(p.get("vmx_path") or "")
                if not vmx or not src.isfile(vmx):
                    raise l6g_vmdisk.Bad("no machine file")
                text = src.read_text(vmx, "")
                machine, chains = vmx, [[os.path.normpath(Source.join(os.path.dirname(vmx), d) if not d.startswith("/") else d)]
                                         for d in l6g_vmdisk.vmx_disks(text)]
                extra = [Source.join(os.path.dirname(vmx), f) for f in src.listdir(os.path.dirname(vmx))
                         if f.lower().endswith(".vmdk")]           # extents and snapshot deltas the descriptors name
                info = l6g_vmdisk.vmx_info(text)
            else:
                machine = self.vbox_file(folder, n)
                if not machine:
                    raise l6g_vmdisk.Bad("no machine file")
                data = src.read_text(machine, "")
                base = os.path.dirname(machine)
                chains = [[os.path.normpath(Source.join(base, x) if not x.startswith("/") else x) for x in chain]
                          for _, chain in l6g_vmdisk.vbox_disks(data)]
                extra, info = [], l6g_vmdisk.vbox_info(data)
        except (l6g_vmdisk.Bad, ValueError) as e:
            self.plan.cannot(f"{label} ({typ})", VM_MISSING.format("VirtualBox" if typ == "virtualbox" else "VMware") + f" ({e})")
            return
        files = sorted({f for c in chains for f in c} | set(extra))
        if not chains or any(not src.isfile(f) for f in files):
            self.plan.cannot(f"{label} ({typ})", VM_MISSING.format("VirtualBox" if typ == "virtualbox" else "VMware"))
            return
        self.ctx.file("images", "vm-machine", machine, info={"node": label, "platform": typ, "machine": info})
        for f in files:
            if not self.ctx.is_claimed(f):
                self.ctx.file("images", "vm-disk", f, info={"node": label, "platform": typ, "convert": "qcow2"})
        self.plan.add("images", common.Item("vm-node", label, machine, 0, hash_of(chains),
                                             {"platform": typ, "chains": chains, "convert": "qcow2", "machine": info}))

    def vbox_file(self, folder, n):
        """The .vbox of a VirtualBox node: a linked clone's in the project, else the machine VirtualBox registered by
        that name (its registry), else the default folder."""
        if n.get("node_id"):
            for f in self.src.walk(Source.join(folder, "project-files", "virtualbox", str(scalar(n["node_id"])))):
                if f.endswith(".vbox"):
                    return f
        name = str(scalar(as_dict(n.get("properties")).get("vmname")) or "")
        if not name:
            return None
        homes = ["/root"] + [Source.join("/home", u) for u in self.src.listdir("/home")]
        for h in homes:
            reg = self.src.read_text(Source.join(h, ".config/VirtualBox/VirtualBox.xml"), "") or ""
            for m in re.finditer(r'<MachineEntry[^>]*src="([^"]+)"', reg):
                if os.path.basename(m.group(1)) == name + ".vbox" and self.src.isfile(m.group(1)):
                    return m.group(1)
            p = Source.join(h, "VirtualBox VMs", name, name + ".vbox")
            if self.src.isfile(p):
                return p
        return None

    def image_here(self, img):
        """A node names its image by file name (under images/<kind>/) or, in older projects, by absolute path."""
        if img.startswith("/"):
            return self.src.isfile(img)
        return any(self.src.isfile(Source.join(d, sub, img)) for d in self.dirs["images_path"]
                   for sub in ("", "QEMU", "IOU", "IOS"))

    def node_files(self, folder, emu, info):
        if emu == "docker":
            self.ctx.tree("device_disks", "container-volume", folder, info=info)
            return
        roots = [Source.join(d, "QEMU") for d in self.dirs["images_path"]] + self.dirs["images_path"]
        for f in self.src.walk(folder):
            name = os.path.basename(f)
            if self.ctx.is_claimed(f):
                continue                                    # a VirtualBox clone's files: carried with its node (vm_node)
            if name.endswith((".log", ".pid", ".hist")) or name.endswith("_log.txt") or name == "iourc":
                self.ctx.skip(f, "a log, history or licence copy the emulator writes at each start")
            elif name.endswith(".ghost"):
                self.ctx.skip(f, "a Dynamips ghost memory cache: rebuilt from the image")
            elif name.lower().endswith(DISK_EXT):
                common.overlay(self.ctx, f, info=info, image_roots=roots)
            elif name.startswith("nvram") or name.endswith("_nvram"):
                self.ctx.file("device_disks", "nvram", f, info=info)
            elif name.startswith("vlan.dat"):
                self.ctx.file("device_disks", "vlan-db", f, info=info)
            elif name.endswith(("_rom", "_bootflash", "_flash0", "_flash1", "_disk0", "_disk1", "_slot0", "_slot1")):   # a 2600's flash0/1 (full review 12-06, C17)
                self.ctx.file("device_disks", "flash", f, info=info)
            elif name.endswith((".cfg", ".vpc")) or name in ("startup-config", "private-config"):
                self.ctx.file("configs", "node-config", f, info=info)

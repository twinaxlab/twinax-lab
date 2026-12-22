"""PNETLab: EVE-shaped (the same /opt/unetlab tree, `.unl` labs, images, templates, pnet bridges), with its own
differences, read from its public files (the open `pnetlab_main` tree) and docs:

- accounts in MySQL `pnetlab_db`: `users` carries the pod itself (`pod`) plus `lab_session`, `user_status` (1 active),
  `user_workspace`, `max_node`, `max_node_lab`; `role` is a number into `user_roles` (name, workspace, RAM/CPU/disk
  quotas). Passwords are unsalted sha256, as on EVE-NG.
- running labs are sessions: `lab_sessions` (id, lab id, pod, joined users, lab path, running) and `node_sessions` (id,
  node id in the lab, its lab session, console port, type, pod). Device disks sit in `/opt/unetlab/tmp/<lab session>/
  <node session>/`, so they are mapped back to their lab and node through those two tables.
- the web store module `/opt/unetlab/html/store` is platform code.
"""
from . import common, eve
from .common import Item, Source, hash_of


def looks_like(src):
    if src.isdir("/opt/unetlab/html/store"):
        return True
    if "'PNET'" in (src.read_text("/opt/unetlab/html/includes/init.php", "") or ""):
        return True
    for d in ("/", "/root"):
        for f in src.listdir(d):
            if f.endswith(".sql") and "lab_sessions" in (common.sql_dump(src, Source.join(d, f)) or {}):
                return True
    return False


def read(ctx):
    PnetReader(ctx).run()


class PnetReader(eve.EveReader):
    flavour = "PNETLab"
    db_marker = "lab_sessions"
    db_name = "pnetlab_db"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.lab_sessions, self.node_sessions = {}, {}

    def read_tables(self, path, tables):
        roles = {}
        for r in tables.get("user_roles", {}).get("rows", []):
            info = {"id": r.get("user_role_id"), "workspace": r.get("user_role_workspace"), "ram": r.get("user_role_ram"),
                    "cpu": r.get("user_role_cpu"), "hdd": r.get("user_role_hdd"), "note": r.get("user_role_note")}
            roles[r.get("user_role_id")] = r.get("user_role_name")
            self.plan.add("accounts", Item("role", str(r.get("user_role_name")), path, 0, hash_of(r), info))
        for r in tables["users"]["rows"]:
            name, pod = r.get("username"), r.get("pod")
            # its administrators are role number 0 and no other (isAdmin() there), whatever name a role was given
            role = r.get("role")
            admin = str("" if role is None else role).strip() in ("", "0")
            named = str(roles.get(role, role))
            if not admin and common.platform_role(named) == "admin":
                named += f", role {role}"
            info = {"username": name, "email": r.get("email"), "name": r.get("name"),
                    "role": "admin" if admin else named, "folder": r.get("folder"), "expiration": r.get("expiration"),
                    "pod": pod, "workspace": r.get("user_workspace"), "active": str(r.get("user_status", 1)) == "1",
                    "max_node": r.get("max_node"), "max_node_lab": r.get("max_node_lab"),
                    "lab_session": r.get("lab_session"), "hash_kind": common.hash_kind(r.get("password"))}
            self.add_account(path, r, info)
            if pod is not None:
                self.pod_user[pod] = name
                pinfo = {"pod": pod, "username": name}
                self.plan.add("pods", Item("pod", f"pod {pod}", path, 0, hash_of(pinfo), pinfo))
        for r in tables.get("lab_sessions", {}).get("rows", []):
            sid = r.get("lab_session_id")
            info = {"id": sid, "lab_id": r.get("lab_session_lid"), "pod": r.get("lab_session_pod"),
                    "joined": r.get("lab_session_joined"), "lab": r.get("lab_session_path"),
                    "running": str(r.get("lab_session_running")) == "1"}
            self.lab_sessions[sid] = info
            self.plan.add("pods", Item("lab-session", f"lab session {sid}", path, 0, hash_of(r), info))
        for r in tables.get("node_sessions", {}).get("rows", []):
            self.node_sessions[r.get("node_session_id")] = r

    def device_disks(self):
        for ls in self.src.listdir(self.tmp):
            if not eve._number(ls):
                continue
            sess = self.lab_sessions.get(int(ls)) or {}
            for ns in self.src.listdir(Source.join(self.tmp, ls)):
                if not eve._number(ns):
                    continue
                folder = Source.join(self.tmp, ls, ns)
                info = {"lab_session": int(ls), "node_session": int(ns)}
                node = self.node_sessions.get(int(ns))
                if sess and node:
                    lab = Source.join(self.labs_root, str(sess["lab"])) if sess.get("lab") else self.lab_of(sess.get("lab_id"))
                    nid = node.get("node_session_nid")
                    n = (self.lab_nodes.get(lab) or {}).get(nid, {})
                    info.update(lab=lab, lab_id=sess.get("lab_id"), node=nid, pod=sess.get("pod"), iol_id=node.get("node_session_iol"),
                                node_name=n.get("name"), node_type=n.get("type"), image=n.get("image"),
                                user=self.pod_user.get(sess.get("pod")))
                else:
                    self.plan.warn(f"{folder}: no session row says which lab and node this device disk belongs to: not "
                                   f"brought (E3-15: the copy cannot place it); copy it by hand if you need it")
                self.node_folder(folder, info)

    def platform_code(self):
        p = Source.join(self.html, "store") if self.html else None
        if p and self.src.exists(p):
            self.ctx.skip(p, "the platform's web store module (program files): twinax has its own", tree=True)
        super().platform_code()

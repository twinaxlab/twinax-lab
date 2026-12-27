"""What the EVE-compatible API stands on: twinax's own stores and engine, behind one object.

Every method is a small door to another part of twinax (contracts C1-C6 of the EVE removal): accounts (C3), the lab
store (C1), device definitions (C2), images (C5), outside networks (C6), the engine. Each is reached when it is first
needed and only if it is there, so this package loads on its own; the tests put their own doors in place of these.
"""
import contextlib, os, re, shutil, subprocess, sys, threading, time

import labpath

DATA = "/var/lib/twinax/data"                # core.DATA
LABS = "/var/lib/twinax/labs"                  # core.LABS (not imported here: core makes folders)
VERSION = "6.2.0-4"                 # the API level scripts were written against: what /api/status says in "version"

# a picture's plain file name, or one of the user's own: twinax/<file>, twinax/<icon pack>/<file> (iconpacks.PACK); never a path out
ICON_NAME = re.compile(r"(uploaded/([a-z0-9][a-z0-9-]{0,39}/)?)?[A-Za-z0-9_+ .-]{1,120}\.(svg|png|jpg)")


class StopFailed(Exception):
    """A lab's devices did not all stop before its deletion: nothing is removed."""

class Store:
    """Lab files by their API address ("/folder/name.unl", as scripts write it): the file is `<name>.yaml` (labpath), read
    and written through the lab store; its callers hold it as the `.unl` document the old API was a view of."""

    def __init__(self, root=LABS):
        self.root = root
        self._locks, self._guard = {}, threading.Lock()

    def path(self, rel):
        """The place of an API address, as written; None for one that leaves the labs folder or climbs with "..": an address
        is used as written, never followed through ".." (api.norm; audit 12-13 B2-01, "/alice/../bob/x.unl" was followed)."""
        p = os.path.normpath(os.path.join(self.root, str(rel).lstrip("/")))
        if "\0" in str(rel) or ".." in str(rel).split("/") or not (p == self.root or p.startswith(self.root.rstrip("/") + "/")):
            return None
        return p

    def file(self, rel):
        """The lab file of an API address, or None for an address that names no lab."""
        p = self.path(rel)
        return labpath.address(p) if p and p.endswith(labpath.OLD) else None

    def is_dir(self, rel):
        p = self.path(rel)
        return bool(p) and os.path.isdir(p)

    def exists(self, rel):
        p = self.file(rel)
        return bool(p) and os.path.isfile(p)

    def read(self, rel):
        import labstore
        return labstore.tree(self.file(rel))

    def write(self, rel, tree, new=False):
        """The lab's document in place of the old one, whole (a reader sees the old file or the new, never a part).
        new=True: a lab under a name that must be free; FileExistsError, and nothing changed, when it is taken (the check
        and the write are one step: onewriter)."""
        import labstore, onewriter
        p, body = self.file(rel), labstore.text(tree)     # made before the file is opened: a tree that cannot be written
        tmp = os.path.join(os.path.dirname(p), f".{os.path.basename(p)}.twx.tmp")      # leaves no empty .twx.tmp (B1-09c)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        self._like(tmp, p if os.path.exists(p) else os.path.dirname(p))
        onewriter.publish(tmp, p, new)

    def add(self, rel, tree, held=None):
        """A lab from outside (an import) under rel, or under the next free name (name-2, name-3...) when rel is taken:
        never in place of a lab that is there. One that had to take another name is a lab of its own (a new id, new
        hardware ids), as in the app's own import. -> the address it got. held (an ExitStack): the lab stays held until
        it closes, so an import that takes it back removes nobody else's write (final review 12-09, C11)."""
        import uuid
        for i in range(1, 10000):
            cand = rel if i == 1 else f"{rel[:-4]}-{i}.unl"
            with contextlib.ExitStack() as mine:
                free = mine.enter_context(self.writing(cand, wait=0))
                if not free or self.exists(cand):
                    continue
                # a new lab too when its id is another lab file's (the same archive imported into a second folder):
                # one id, two files shared devices, links and day-0 files (audit 12-13, B1-05)
                if i > 1 or self._id_taken(tree.getroot().get("id")):
                    root = tree.getroot()
                    root.set("name", os.path.basename(cand)[:-4])
                    root.set("id", str(uuid.uuid4()))
                    for n in root.iter("node"):
                        if n.get("uuid"):
                            n.set("uuid", str(uuid.uuid4()))
                try:
                    self.write(cand, tree, new=True)
                    if held is not None:
                        held.push(mine.pop_all())
                    return cand
                except FileExistsError:
                    continue
        raise FileExistsError(rel)

    @staticmethod
    def _id_taken(lab_id):
        """A lab file (either format, the Trash too) carries this id: labs.id_elsewhere; False where labs is not loaded."""
        labs = sys.modules.get("labs")
        return bool(lab_id) and labs is not None and hasattr(labs, "id_elsewhere") and labs.id_elsewhere(lab_id, "")

    def _like(self, new, model):
        """A file twinax writes for a lab belongs to whoever the lab (or its folder) belongs to."""
        os.chmod(new, 0o644)
        with contextlib.suppress(OSError):
            st = os.stat(model)
            if os.getuid() == 0:
                os.chown(new, st.st_uid, st.st_gid)

    def remove(self, rel):
        if not self.exists(rel):
            return False
        os.remove(self.file(rel))
        return True

    def rename(self, old, new):
        """Never onto a lab that is there: FileExistsError, and the old one stays as it is."""
        import onewriter
        onewriter.rename_new(self.file(old), self.file(new))

    def listdir(self, rel):
        """(folder names, [(lab file name as the API shows it, modification time)]) of a folder."""
        d, folders, labs = self.path(rel), [], {}
        for name in os.listdir(d):
            p = os.path.join(d, name)
            if os.path.isdir(p):
                folders.append(name)
            elif labpath.is_lab(name) and os.path.isfile(p) and not labpath.foreign(p):
                labs[labpath.api(name)] = int(os.path.getmtime(p))
        return folders, sorted(labs.items())

    @contextlib.contextmanager
    def writing(self, rel, wait=25):
        """One writer of a lab at a time, and the live engine's own saves of that lab held meanwhile (they then go on
        top of what was written here). False is given when the lab stayed busy for `wait` seconds."""
        p = self.file(rel)                     # the engine holds the lab under its file's own name
        with self._guard:
            lock = self._locks.setdefault(p, threading.Lock())
        if not lock.acquire(timeout=wait):
            yield False
            return
        try:
            engine = sys.modules.get("engine")
            hold = getattr(engine, "eve_writing", None) if engine is not None else None
            with (hold(p) if hold else contextlib.nullcontext()):
                yield True
        finally:
            lock.release()


class Backend:
    def __init__(self, labs=LABS, data=DATA, **doors):
        self.labs, self.data = labs, data
        self.store = Store(labs)
        self._cache = {}
        for k, v in doors.items():             # a test's (or the service's) own door in place of one below
            setattr(self, k, v)

    def _once(self, key, make, ttl=10, stamp=None):
        """make() kept for ttl seconds, and only while stamp() (its source's state on disk) is unchanged: an image pulled
        or copied in is seen at once, not after the ttl (a device added 3 s after a pull had no image, lane proof 12-07)."""
        now = stamp() if stamp else None
        hit = self._cache.get(key)
        if hit is None or hit[2] != now or time.monotonic() - hit[0] > ttl:
            hit = self._cache[key] = (time.monotonic(), make(), now)
        return hit[1]

    @staticmethod
    def _mtimes(paths):
        out = []
        for p in paths:
            try:
                out.append(os.stat(p).st_mtime_ns)
            except OSError:
                out.append(None)
        return tuple(out)

    # ------------------------------------------------------------ accounts and policy (C3)
    @property
    def accounts(self):
        import accounts
        return accounts

    def decide(self, user, method, path, bpaths):
        """Roles, folder locks, quotas and validity for a call, as (allowed, reason). None: no policy to ask (every
        account then acts as before); (None, why): the policy could not be asked. The default account with its default
        password gets only its own password change, policy file or not (full review 12-06, D12)."""
        refused = self.firstrun_refusal(user, method, path)
        if refused:
            return False, refused
        if not os.path.isfile(os.path.join(self.data, "policy.json")):
            return None
        try:
            import policy
        except ImportError:
            return None
        try:
            return policy.decide(user["username"], user.get("folder") or "/", user.get("tenant"), method, path, bpaths)
        except Exception as e:
            return None, f"{type(e).__name__}: {e}"

    def listing_filter(self, user):
        """shown(path, is_lab) for a folder listing of this account, or None (everything shown): policy.listing_filter."""
        if not os.path.isfile(os.path.join(self.data, "policy.json")):
            return None
        try:
            import policy
            return policy.listing_filter(user["username"], user.get("folder") or "/")
        except Exception:
            return lambda p, is_lab: False                   # the rules could not be read: no other folder is named

    def firstrun_refusal(self, user, method, path):
        """The service's first-run gate (core.firstrun) for this call: its sentence while the default password is still
        set on this account and the call is not that account's own password change; "" otherwise."""
        core = sys.modules.get("core")
        fr = getattr(core, "firstrun", None)
        try:
            st = fr() if fr else None
        except Exception:
            st = None
        name = (user or {}).get("username")
        if st and st.get("default") and name == st.get("user") and not (method == "PUT" and path == f"/api/users/{name}"):
            return getattr(core, "FIRSTRUN_SAY", "choose your own password first")
        return ""

    # ------------------------------------------------------------ device definitions (C2) and images (C5)
    def cpu_vendor(self):
        def read():
            try:
                with open("/proc/cpuinfo") as f:
                    m = re.search(r"vendor_id\s*:\s*(\S+)", f.read(8192))
                return m.group(1) if m else "other"
            except OSError:
                return "other"
        return self._once("vendor", read, ttl=3600)

    def _definitions(self):
        def load():
            try:
                import devdefs
                out = {}
                for n in devdefs.names():
                    d = devdefs.get(n, self.cpu_vendor())
                    if d:
                        out[n] = d
                import l6d_multivm                 # devices made of several VMs (brief L6d): twinax's own, over those families
                for n in l6d_multivm.BUNDLES:
                    d = l6d_multivm.definition(n, self.cpu_vendor())
                    if d:
                        out[n] = d
                import l6f_switches
                return {**out, **l6f_switches.definitions()}     # the built-in switches (brief L6f)
            except ImportError:
                return {}                      # no definitions shipped: none listed (twinax has no other template folder)
        def own():                             # the admin's own definitions: one added or deleted is listed at once (smoke 12-09)
            try:
                import devdefs
                return self._mtimes([devdefs.CUSTOM])
            except ImportError:
                return None
        return self._once("defs", load, ttl=30, stamp=own)

    def definition(self, name):
        return self._definitions().get(name)

    def has_template(self, name):
        return name in self._definitions() or self.own_type(name) is not None

    def own_type(self, name):
        """The sizes of a type of twinax's own on a base family (FRR router, DNS server, cEOS): an import makes it too. None: no such type."""
        try:
            import devtypes, enginetypes
            nt = enginetypes.STORE.get(name) if devtypes.ID_OK.match(name) else None
        except ImportError:
            return None
        if not nt or nt.get("base") not in self._definitions():
            return None
        return {**(nt.get("limits") or {}), "ethernet": (nt.get("interfaces") or {}).get("default")}

    def templates(self):
        """{family: description}; a family with no image on this server reads "<description>.missing"."""
        out = {}
        for n, d in self._definitions().items():
            if d.get("description") is not None:
                out[n] = str(d["description"]) + ("" if self.available(n, d) else ".missing")
        return dict(sorted(out.items(), key=lambda kv: kv[1].lower()))

    def available(self, name, d):
        kind = d.get("type")
        if name == "vpcs" or kind in ("ethswitch", "ethhub", "frswitch", "atmswitch"):    # nothing to download
            return True
        if name == "iol":
            return bool(self.images("iol", name))
        if name == "docker":
            return bool(self.images("docker", name))
        # the family's own prefix, as images() reads it: "xrv-" is inside "iosxrv-1" (audit 12-13, D1-12)
        if kind == "dynamips":
            return any(f.startswith(f"{name}-") for f in self._folder("dynamips"))
        if d.get("multivm"):
            return bool(self.images("qemu", name))
        return any(f.startswith(f"{name}-") for f in self._folder("qemu"))

    def image_roots(self, kind):
        """The folders of one kind's images, twinax's first (TWINAX_IMAGES honoured), then EVE's while it is there: the
        same subfolder in each (IOL in iol/bin, full review 12-06, D4)."""
        import imagepaths
        sub = {"qemu": "qemu", "iol": "iol/bin", "dynamips": "dynamips"}[kind]
        return [os.path.join(r, sub) for r in imagepaths.roots()]

    def _folder(self, kind):
        import imagepaths

        def scan():                     # only names a start takes: one it refuses was listed, then failed (audit 12-13, BD3-03)
            names = set()
            for root in self.image_roots(kind):
                if os.path.isdir(root):
                    names.update(n for n in os.listdir(root) if imagepaths.NAME_OK.match(n) and (
                        imagepaths.holds_disks(os.path.join(root, n)) if kind == "qemu" else not os.path.isdir(os.path.join(root, n))))
            return sorted(names)
        return self._once(("folder", kind), scan, ttl=5, stamp=lambda: self._mtimes(self.image_roots(kind)))

    def container_images(self):
        """twinax's own container image store (registry.py), and EVE's Docker while it is there (D4)."""
        def ask():
            got = set()
            try:
                import registry
                got.update(registry.Store().images())
            except Exception:
                pass
            exe = shutil.which("docker")
            if exe:
                try:
                    p = subprocess.run([exe, "-H=tcp://127.0.0.1:4243", "images", "--format", "{{.Repository}}:{{.Tag}}"],
                                       capture_output=True, text=True, timeout=5)
                    got.update(p.stdout.splitlines())
                except (OSError, subprocess.SubprocessError):
                    pass
            return sorted(l for l in got if l and "<none>" not in l and "linuxserver/chromium" not in l and "twinax-snap/" not in l)
        def index():
            try:
                import registry
            except Exception:
                return None
            return self._mtimes([os.path.join(registry.DEFAULT_ROOT, "images.json")])
        return self._once("ctr", ask, ttl=10, stamp=index)

    def images(self, kind, template):
        """The images a node of this family can run, in the old API's order (by name)."""
        if kind == "vpcs":
            return [""]
        if kind == "iol":
            return [f for f in self._folder("iol") if f.endswith(".bin") and len(f) > 4]
        if kind == "qemu":
            import l6d_multivm
            if l6d_multivm.is_bundle(template):     # its control family's images that have every other part's beside them
                return l6d_multivm.images(template, self._folder("qemu"), self.cpu_vendor())
            return [f for f in self._folder("qemu") if re.match(rf"{re.escape(str(template))}-.+$", f)]
        if kind == "dynamips":
            return [f for f in self._folder("dynamips") if re.match(rf"{re.escape(str(template))}-.+\.image$", f)]
        if kind == "docker":
            return self.container_images()
        return []

    # ------------------------------------------------------------ icons and outside networks (C6)
    icon_dirs = ("/opt/unetlab/html/images/icons", "/opt/twinax/www/images/icons")
    net_icon_dirs = ("/opt/unetlab/html/images/net_icons", "/opt/twinax/www/images/net_icons")

    def _icon_files(self, dirs):
        def scan():
            names, found = set(), False
            for d in dirs:
                if os.path.isdir(d):
                    found = True
                    names.update(f for f in os.listdir(d) if re.search(r"\.(svg|png|jpg)$", f) and os.path.isfile(os.path.join(d, f)))
            if found and dirs == self.icon_dirs:
                # and the icon each device definition names: the app draws it by the device's kind, with or without a
                # file of that name. The folder holds twinax's own symbols only, so every definition's icon was "not
                # known" and each new device was drawn as a router (second pass 12-08, P-31)
                try:
                    names.update(str(d["icon"]) for d in (self._definitions() or {}).values() if isinstance(d, dict) and d.get("icon"))
                except Exception:
                    pass
            return sorted(names) if found else None
        return self._once(("icons", dirs), scan, ttl=30)

    def icons(self):
        return {f: f for f in self._icon_files(self.icon_dirs) or []}

    def net_icons(self):
        return {f: f for f in self._icon_files(self.net_icon_dirs) or []}

    def icon_ok(self, name):
        """A picture a node may use: any name ICON_NAME takes, there or not. The app draws a name without a file by its kind
        (Desktop.png is a PC), so it is kept: taken for unknown, every device of a moved lab or of a script written for the
        old platform was answered, and saved by an edit, as a router (cutover 12-10; P-31 had closed the definitions' own), and
        so was every device with a picture of an icon pack (recheck 8)."""
        return bool(ICON_NAME.fullmatch(str(name)))

    def net_icon_ok(self, name):
        """A picture a network may be given: a lab's own choice is kept, as for a node (the app draws networks itself). It was
        refused, so a moved lab's networks were answered with a stand-in icon and an edit of one failed (audit 12-08, M83)."""
        return bool(ICON_NAME.fullmatch(str(name)))

    def network_types(self):
        """bridge, ovs and the ten cloud names old labs use (pnet0..pnet9: twinax maps each to a real outside network)."""
        return {t: t for t in ["bridge", "ovs"] + [f"pnet{i}" for i in range(10)]}

    # ------------------------------------------------------------ the engine
    def _engine(self):
        mods = [sys.modules.get(m) for m in ("core", "live", "engine")]
        return mods if all(mods) and hasattr(mods[1], "verb_and_wait") else None

    def running(self, tenant, lab_id):
        """The ids of this lab's nodes that run now in that pod."""
        eng = self._engine()
        if not eng:
            return set()
        try:
            return {int(n) for lab, n in eng[0].running_pairs(tenant) if lab == lab_id}
        except Exception:
            return set()

    def power(self, verb, rel, doc, user, ids):
        """start / stop / wipe of the given nodes (None: every node), waited for. -> 0, or the message number."""
        eng = self._engine()
        ids = sorted(doc.nodes()) if ids is None else [int(i) for i in ids]
        fail = {"start": 12, "wipe": 13}.get(verb, 9)
        if not ids:
            return 0
        if not eng:
            return fail if verb == "start" else 0
        core, live, engine = eng
        who = {"tenant": int(user["tenant"]), "username": user["username"], "lab": labpath.address(rel), "role": user.get("role", "admin")}
        try:
            got = live.verb_and_wait(engine.get(self.store.file(rel)), verb, ids, who)
        except Exception as e:
            print(f"eveapi {verb} {rel} {ids}: {type(e).__name__}: {e}", flush=True)
            return fail
        if verb == "start":
            # a start still under way when the wait ends was taken and goes on: it is not a failure (the old platform
            # answered once the device was launched). Answered "failed", a script sent the same starts again while the
            # first ones were succeeding (audit 12-08, M12). One that ended, and failed, is a failure
            return 0 if all(got[i][0] for i in ids if i in got) else fail
        return 0 if all(got.get(i, (False,))[0] for i in ids) else fail

    def export(self, rel, doc, user, nid):
        """Running configs saved as start configs: one node, or every running one (None). -> 0 or the message number.
        Nothing runs: nothing to do. twinax's own exporter reads them (cfgrunner.py: each family's own method, over
        its console) and keeps each one as the lab's saved config as soon as it is read. A device of a family with no
        export method is left out of a whole lab's export, as it always was, and is "not supported" (19) when it is
        asked for by itself; a device that did not answer (or asks for a login its settings do not hold) is 16, with
        its own sentence on twinax's route (/api/twinax/configs/export) and in the service's journal."""
        up = self.running(user["tenant"], doc.id)
        if nid is not None and int(nid) not in up:
            return 16
        if not up:
            return 0
        runner = self.exporter()
        if runner is None:
            return 19
        try:
            out = runner.export(labpath.address(rel), [int(nid)] if nid is not None else sorted(up), int(user["tenant"]), user["username"])
        except Exception as e:
            print(f"eveapi export {rel} {nid}: {type(e).__name__}: {e}", flush=True)
            return 16
        for r in out["results"]:
            if r["result"] not in ("exported", "no_method"):
                print(f"eveapi export {rel} node {r['node']}: {r.get('reason')}", flush=True)
        got = {r["result"] for r in out["results"]}
        if out.get("warning"):                 # read, and not written to the lab's file (a full disk): they are in memory
            print(f"eveapi export {rel} {nid}: not saved: {out['warning']}", flush=True)   # only, a power cut loses them:
            return 16                          # never "success" (audit 12-08, M59)
        if nid is not None and got == {"no_method"}:
            return 19
        return 0 if got <= {"exported", "no_method"} else 16

    def exporter(self):
        """twinax's reader of running configs (cfgrunner.RUNNER), or None where the engine does not run."""
        if not self._engine():
            return None
        try:
            import cfgrunner
            return cfgrunner.RUNNER
        except ImportError:
            return None

    def lab_stop(self, rel, doc, user):
        """Before a lab is deleted: every device of it stops, in every pod and on every machine. When one does not stop,
        StopFailed: the delete is refused, the lab's file and its folder stay, so the device that still runs can be
        managed and the delete asked again (Codex part 3, B28: it was logged and the lab removed)."""
        labs = sys.modules.get("labs")
        try:
            if self._engine() and labs is not None and hasattr(labs, "stop_devices") and self.store.exists(rel):
                if labs.id_elsewhere(doc.id, self.store.file(rel)):
                    return                     # another copy of this lab runs these devices: they stay (B1-07, as the Trash)
                got = labs.stop_devices(self.store.file(rel))
                if isinstance(got, dict) and got.get("failed"):
                    raise StopFailed(f"not stopped: {got['failed']}")
            elif self._engine() and doc.nodes():
                if self.power("stop", rel, doc, user, None):
                    raise StopFailed("its devices did not all stop")
        except StopFailed:
            raise
        except Exception as e:
            raise StopFailed(f"its devices were not all stopped: {type(e).__name__}: {e}")

    # ------------------------------------------------------------ an account's role: the rights rules' own (policy.py)
    def role_of(self, name):
        """The role the rights rules go by for this account, or None where they are not loaded (the account's own then)."""
        pol = sys.modules.get("policy")
        try:
            return pol.role_of(name) if pol is not None else None
        except Exception:
            return None

    def pod_of(self, name):
        try:
            import accounts
            p = accounts.pod_of(name)
            return None if p is None or int(p) < 0 else int(p)
        except Exception:
            return None

    def devices_up(self, pod):
        """How many devices run in this account's space, on every machine that answers."""
        core = sys.modules.get("core")
        rows = core.running_rows() if core is not None and hasattr(core, "running_rows") else []
        return sum(1 for r in rows if str(r["tenant"]) == str(pod))

    def account_forget(self, name, pod):
        """After an account was deleted: what twinax kept for it goes (policy.forget_account). Never raises."""
        pol = sys.modules.get("policy")
        if pol is None or not hasattr(pol, "forget_account"):
            return
        try:
            pol.forget_account(name, pod)
        except Exception as e:
            print(f"eveapi users: what was kept for {name} was not all removed: {type(e).__name__}: {e}", flush=True)

    def role_give(self, name, role):
        """A new account gets the role it was made with (admin, editor or user) in the rights rules; without this it had
        the rules' default, whatever the request said."""
        pol = sys.modules.get("policy")
        if pol is None or role not in getattr(pol, "ROLES", ()):
            return
        try:
            pol.set_role(name, role)                    # assigned: a leftover entry under the name never wins (r9)
        except Exception as e:
            print(f"eveapi users: the role of {name} was not written: {type(e).__name__}: {e}", flush=True)

    def day0_follow(self, old_id, new_id):
        """A cloned lab's devices keep their first-configuration files (kept by lab id): copied to the copy's id, as the
        app's own clone does (labs._day0_follow), BEFORE the copy is published: a failure here is the clone's failure,
        and what was copied is taken back (before, "cloned" with devices that booted without their first configuration;
        final review 12-09, C12)."""
        if not old_id or not new_id:
            return 0
        import day0files
        try:
            return len(day0files.store().copy(old_id, new_id, None))
        except Exception as e:
            print(f"eveapi clone: the first-configuration files of {old_id} were not copied to {new_id}: {type(e).__name__}: {e}", flush=True)
            self.day0_forget(new_id)
            raise

    def day0_forget(self, lab_id):
        """A copy that was not published: its first-configuration files go."""
        with contextlib.suppress(Exception):
            import day0files
            day0files.store().forget(lab_id)

    def ports_held(self, doc, user, nid, name):
        """Why this device's number of ports cannot change now (it runs, starts, or that cannot be told), else ""."""
        up, eng = nid in self.running(user["tenant"], doc.id), self._engine()
        if eng and not up:
            live = eng[1]
            try:
                live.need_known(doc)
                up = nid in live.remote_running(doc)
                if not up and live._starting_now(doc, nid):
                    return f"{name} is starting: wait until it runs, then stop it to change its number of ports"
            except Exception as e:                   # live's own refusal, or unreadable: never "it does not run"
                return getattr(e, "msg", None) or str(e)
        return f"stop {name} first to change its number of ports" if up else ""

    def rewire(self, rel, user, lab_id):
        """After a call that changed a lab's cables: its running devices' ports follow the file, as after the canvas's own
        edit (live.do_op). Before, the cable was gone from the lab and its traffic went on (G step 5). Never raises."""
        eng = self._engine()
        if not eng:
            return
        live = eng[1]
        try:
            lab = live.lab_now(self.store.file(rel), lab_id)
            if lab is not None:                      # None: removed meanwhile, with everything it ran
                live.refresh_cluster(lab, int(user["tenant"]))
        except Exception as e:
            print(f"eveapi rewire {rel}: {type(e).__name__}: {e}", flush=True)

    def lab_refusal(self, user, rel):
        """Why this account may not change the lab at `rel` (policy.lab_refusal), or None."""
        pol = sys.modules.get("policy")
        return pol.lab_refusal(user.get("username", ""), labpath.address(rel), "edit") if pol is not None and hasattr(pol, "lab_refusal") else None

    def let_go(self, rel):
        """Before a lab's file changes its name: the live engine saves the lab's unsaved edits into the file and forgets
        the lab. False when they could not be saved (the rename must not go on without them)."""
        engine = sys.modules.get("engine")
        if engine is None or not hasattr(engine, "forget"):
            return True
        try:
            engine.forget(self.store.file(rel))
            return True
        except OSError:
            return False

    def node_forget(self, lab_id, nid):
        """After a device is deleted from a lab's file: everything it left goes aside or away as the canvas's delete does
        (live.node_deleted: its state, day-0 files, snapshot records, and its files off the request's thread); before,
        only the files went (P-11; final review 12-09, helper item 13). Never raises."""
        live = sys.modules.get("live")
        if live is None or not hasattr(live, "node_deleted"):
            return
        try:
            live.node_deleted(lab_id, int(nid))
        except Exception as e:
            print(f"eveapi delete node {nid} of {lab_id}: {type(e).__name__}: {e}", flush=True)

    def number_given(self, lab_id, nid):
        """Before a node number is given out by the API's add: as the canvas's add (live.number_given). -> None, or why
        the number cannot be given now."""
        live = sys.modules.get("live")
        if live is None or not hasattr(live, "number_given"):
            return None
        try:
            live.number_given(lab_id, int(nid))
        except Exception as e:
            return str(getattr(e, "msg", e))
        return None

    def lab_forget(self, lab_id):
        """After a lab's file is gone: what twinax kept for it goes too (its wanted state, link values, day-0 files, the
        members' copies). Never when another lab file still carries that id (a lab
        imported twice keeps its id): that lab lives, and those are its own."""
        core, labs = sys.modules.get("core"), sys.modules.get("labs")
        if core is None or not lab_id or not hasattr(core, "lab_paths"):
            return
        try:
            core._labids["at"] = 0
            if lab_id in core.lab_paths():
                return
            if labs is not None and hasattr(labs, "forget_lab"):
                labs.forget_lab(lab_id)
        except Exception as e:
            print(f"eveapi delete: lab {str(lab_id)[:8]} was not forgotten everywhere: {type(e).__name__}: {e}", flush=True)

    def stop_all(self, user):
        """Every running device of every account stops. True when nothing was left running by a failure."""
        eng = self._engine()
        if not eng:
            return True
        core, ok = eng[0], True
        try:
            # every builder and machine (core.running_rows), not the old platform's folder alone: on a server without
            # it that list was empty, so this answered "done" and stopped nothing (audit 12-08, M3)
            tenants = sorted({r["tenant"] for r in core.running_rows(strict=True)})
        except Exception:
            return False
        for t in tenants:
            try:
                if core.admin_stop({"tenant": t}, user.get("username") or "admin").get("left"):
                    ok = False                              # a stop refused or timed out: never "done" (12-09, C15)
            except Exception as e:
                if getattr(e, "code", 500) != 404:          # 404: that pod's devices stopped meanwhile
                    ok = False
        return ok

    # ------------------------------------------------------------ the server
    def counts(self):
        core = sys.modules.get("core")
        try:
            if core is None:
                return {}
            rows = core.running_rows()                     # what runs anywhere (M3: the old platform's folder alone gave 0)
            paths = core.lab_paths({r["lab_id"] for r in rows})
            out = dict.fromkeys(("iol", "dynamips", "qemu", "docker", "vpcs"), 0)
            for r in rows:
                lab = paths.get(r["lab_id"])
                kind = ((core.lab_nodes(lab).get(str(r["node"])) if lab else None) or {}).get("type")
                if kind in out:
                    out[kind] += 1
            return out
        except Exception:
            return {}

    def status(self):
        mem = {}
        with contextlib.suppress(OSError), open("/proc/meminfo") as f:
            for line in f:
                k, _, v = line.partition(":")
                mem[k] = int((v.split() or ["0"])[0])
        total = mem.get("MemTotal") or 1
        swap_total = mem.get("SwapTotal", 0)
        try:
            du = shutil.disk_usage(self.labs if os.path.isdir(self.labs) else "/")
            disk = round(100 * du.used / (du.used + du.free))
        except OSError:
            disk = -1

        def switch(path):
            try:
                with open(path) as f:
                    return "enabled" if f.read().strip() == "1" else "disabled"
            except OSError:
                return "unsupported"
        counts = self.counts()
        return {"version": VERSION, "qemu_version": self.qemu_version(), "uksm": switch("/sys/kernel/mm/uksm/run"),
                "ksm": switch("/sys/kernel/mm/ksm/run"), "cpulimit": "enabled", "cpu": self.cpu_percent(), "disk": disk,
                "cached": round(100 - mem.get("Cached", 0) / total * 100), "mem": round(100 - mem.get("MemAvailable", 0) / total * 100),
                "swap": (100 - round(mem.get("SwapFree", 0) / swap_total * 100)) if swap_total else 0,
                **{k: int(counts.get(k, 0)) for k in ("iol", "dynamips", "qemu", "docker", "vpcs")}}

    def qemu_version(self):
        def ask():
            for exe in ("/opt/qemu/bin/qemu-system-x86_64", shutil.which("qemu-system-x86_64")):
                if exe and os.path.exists(exe):
                    try:
                        m = re.search(r"(\d+\.\d+\.\d+)", subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=5).stdout)
                        if m:
                            return m.group(1)
                    except (OSError, subprocess.SubprocessError):
                        pass
            return ""
        return self._once("qemu", ask, ttl=3600)

    def cpu_percent(self):
        def read():
            with open("/proc/stat") as f:
                v = [int(x) for x in f.readline().split()[1:8]]
            return sum(v), v[3] + v[4]
        try:
            a = self._cache.get("cpu0") or read()
            if "cpu0" not in self._cache:
                time.sleep(0.1)
            b = read()
            self._cache["cpu0"] = b
            return round(100 * (1 - (b[1] - a[1]) / max(1, b[0] - a[0]))) if b[0] != a[0] else 0
        except (OSError, ValueError, IndexError):
            return -1

    def ksm(self, on):
        core = sys.modules.get("core")
        try:
            if core is not None and hasattr(core, "ksm_apply"):
                core.ksm_apply(bool(on), remember=True)
            else:
                with open("/sys/kernel/mm/ksm/run", "w") as f:
                    f.write("1" if on else "0")
            return True
        except Exception:
            return False

    def update(self):
        return False                           # the in-app update is its own feature (design part 5); nothing to run yet

    log_dir = "/var/log/twinax"

    # the old platform's log files, by the part of this platform that writes the same things now, into the journal
    JOURNAL_OF = {"access.txt": "service", "api.txt": "service", "error.txt": "service", "php_errors.txt": "service",
                  "unl_wrapper.txt": "devices", "cpulimit.log": "agent"}

    def log_lines(self, name):
        """A log's lines, oldest first, or None. A file in the log folder as before; the old platform's file names are
        answered from the journal, where this platform's services write (audit 12-08, M31: the folder alone was read,
        nothing writes there, and a script reading logs through the API always got an empty list)."""
        base = os.path.basename(str(name))
        try:
            with open(os.path.join(self.log_dir, base), encoding="utf-8", errors="replace") as f:
                return f.read().split("\n")
        except OSError:
            pass
        reader, group = sys.modules.get("l6g_logread"), self.JOURNAL_OF.get(base)
        if reader is None or group is None:
            return None
        try:
            rows = reader.read(group, lines=1000)["lines"]
        except Exception as e:
            print(f"eveapi logs {base}: {type(e).__name__}: {e}", flush=True)
            return None
        return [f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r['t']))} {r['unit']}: {r['text']}" for r in rows]

    def export_dir(self):
        return os.path.join(self.data, "Exports")

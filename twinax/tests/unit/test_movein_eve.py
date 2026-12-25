"""Move to twinax from EVE-NG CE (L7, 2026-12-05): the reader finds everything the platform depends on (labs with their
pictures and configs, device disks with the base image each overlay names, images, the IOL licence, templates, icons,
accounts and pods, docker images and containers with their writable layer, host bridges and which card each sits on,
settings) and names what it cannot carry; files it does not recognise are listed, never dropped."""
import os, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from movein import common

FIX = os.path.join(os.path.dirname(__file__), "..", "movein-fixtures", "eve")
L1 = "8f2c1d4e-1111-4a5b-9c0d-0123456789ab"
L2 = "8f2c1d4e-2222-4a5b-9c0d-0123456789ab"
T = f"/opt/unetlab/tmp/0/{L1}"


def by_path(items):
    return {i.path: i for i in items}


class OddSources(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.src = os.path.join(self.t, "old")
        shutil.copytree(FIX, self.src, symlinks=True)

    def put(self, rel, text):
        os.makedirs(os.path.dirname(os.path.join(self.src, rel)), exist_ok=True)
        with open(os.path.join(self.src, rel), "w") as f:
            f.write(text)

    def test_an_image_folder_without_a_disk_is_named_as_missing(self):
        """G5 12-24 (second review): an empty folder a failed pull left on the source counted as the image; the move-in
        said nothing and its devices failed at start."""
        q = os.path.join(self.src, "opt/unetlab/addons/qemu/vios-15.6")
        say = lambda: [w for w in common.scan(self.src).warnings if "qemu image vios-15.6, which is not in this source" in w]
        self.assertEqual(say(), [])
        for f in os.listdir(q):
            os.remove(os.path.join(q, f))
        self.assertEqual(len(say()), 1)

    def test_a_dump_with_only_a_users_table_is_never_the_accounts(self):
        """Audit 12-13, E3-07: any program's dump with a `users` table (a shop's) was read as the platform's accounts:
        its rows would come as administrators."""
        os.remove(os.path.join(self.src, "root", "eve_ng_db.sql"))
        self.put("root/shop.sql", "CREATE TABLE `users` (`username` varchar(64), `password` varchar(64));\n"
                                  "INSERT INTO `users` VALUES ('shopper','x');\n")
        plan = common.scan(self.src)
        self.assertNotIn("shopper", [i.name for i in plan.accounts])
        self.assertTrue(any("shop.sql has a users table but none of the platform's own" in w for w in plan.warnings))

    def test_a_device_that_runs_says_stop_the_labs_first(self):
        """E3-16: nothing told the owner that the old server's devices must be stopped before the copy."""
        self.put(f"opt/unetlab/tmp/0/{L1}/1/.lock", "")
        warn = [w for w in common.scan(self.src).warnings if "stop every lab" in w]
        self.assertEqual(len(warn), 1)


class Eve(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = common.scan(FIX)

    def test_detected(self):
        self.assertEqual(self.plan.platform, "eve")

    def test_labs_pictures_attachments(self):
        labs = {i.info.get("id"): i for i in self.plan.labs if i.kind == "lab"}
        lab = [i for i in self.plan.labs if i.path == "/opt/unetlab/labs/Owner/router-lab.unl"][0]
        self.assertEqual(lab.info["id"], L1)
        self.assertEqual(lab.info["nodes"], 6)
        self.assertEqual(lab.info["networks"], 3)
        self.assertEqual(lab.info["folder"], "/Owner")
        self.assertEqual(lab.info["author"], "Owner")
        self.assertTrue(lab.sha256)
        self.assertIn(L2, labs)
        pics = [i for i in self.plan.labs if i.kind == "picture"]
        self.assertEqual(len(pics), 1)
        self.assertTrue(pics[0].info["has_map"])
        self.assertEqual(pics[0].size, len(b"PNGFAKE"))
        att = by_path(self.plan.labs)["/opt/unetlab/labs/Owner/notes.txt"]
        self.assertEqual(att.kind, "attachment")

    def test_duplicate_lab_ids_are_kept_and_warned(self):
        dup = [i for i in self.plan.labs if i.kind == "lab" and i.info.get("id") == L2]
        self.assertEqual(len(dup), 2)                       # never "fixed": every store is keyed by the id (trap 3)
        self.assertTrue(any(L2 in w for w in self.plan.warnings))

    def test_unreadable_lab_is_named(self):
        self.assertIn("/opt/unetlab/labs/broken.unl", [c["path"] for c in self.plan.cannot_carry])

    def test_configs_inside_labs_and_run_folders(self):
        cfg = by_path(self.plan.configs)
        self.assertEqual(cfg["/opt/unetlab/labs/Owner/router-lab.unl#config/1"].info["node_name"], "R1")
        self.assertEqual(cfg["/opt/unetlab/labs/Owner/router-lab.unl#config/2"].size, len("hostname SW1"))
        self.assertIn(f"{T}/2/startup-config", cfg)
        self.assertIn(f"{T}/5/startup.vpc", cfg)

    def test_device_disks_with_base_image_and_snapshots(self):
        d = by_path(self.plan.device_disks)
        r1 = d[f"{T}/1/virtioa.qcow2"]
        self.assertEqual(r1.kind, "overlay")
        self.assertEqual(r1.info["backing"], "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2")
        self.assertEqual(r1.info["base_image"], "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2")
        self.assertEqual([s["name"] for s in r1.info["snapshots"]], ["before-ospf"])
        self.assertEqual((r1.info["pod"], r1.info["lab_id"], r1.info["node"]), (0, L1, 1))
        self.assertEqual(r1.info["node_name"], "R1")
        self.assertEqual(r1.info["user"], "admin")
        self.assertEqual(r1.info["lab"], "/opt/unetlab/labs/Owner/router-lab.unl")
        self.assertEqual(d[f"{T}/2/nvram_00002"].kind, "nvram")
        self.assertEqual(d[f"{T}/4/c7200_i4_nvram"].kind, "nvram")
        self.assertEqual(d[f"{T}/6/hda.qcow2"].info["base_image"], "/opt/unetlab/addons/qemu/win-10/hda.qcow2")
        gone = d[f"/opt/unetlab/tmp/1/{L2}/1/hda.qcow2"]
        self.assertIsNone(gone.info["base_image"])
        self.assertTrue(any("gone-1" in w for w in self.plan.warnings))

    def test_runtime_markers_skipped_with_reason(self):
        skipped = {s["path"]: s["reason"] for s in self.plan.skipped}
        self.assertIn(f"{T}/1/.lock", skipped)
        self.assertIn(f"{T}/2/.configured", skipped)
        self.assertIn("/opt/unetlab/wrappers", skipped)
        self.assertIn("/opt/unetlab/data/Logs", skipped)

    def test_unknown_files_reported(self):
        unknown = [u["path"] for u in self.plan.unknown]
        self.assertIn(f"{T}/1/weird.bin", unknown)
        self.assertIn("/opt/unetlab/addons/iol/bin/helper.py", unknown)
        self.assertIn("/opt/unetlab/tmp/stray-upload/part", unknown)

    def test_every_platform_file_is_accounted_for(self):
        """Nothing under the platform's folder is dropped silently: each file is an item, skipped or unknown."""
        plan = self.plan
        seen = {i.path for b in plan.buckets.values() for i in b if i.path}
        trees = [i.path + "/" for b in plan.buckets.values() for i in b if i.path and os.path.isdir(FIX + i.path)]
        seen |= {s["path"] for s in plan.skipped} | {u["path"] for u in plan.unknown}
        src = common.Source(FIX)
        for f in src.walk("/opt/unetlab"):
            self.assertTrue(f in seen or any(f.startswith(t) for t in trees)
                            or any(f.startswith(s["path"] + "/") for s in plan.skipped), f)

    def test_images_and_licence(self):
        im = by_path(self.plan.images)
        self.assertEqual(im["/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2"].info["folder"], "vios-15.6")
        self.assertEqual(im["/opt/unetlab/addons/iol/bin/i86bi_l2.bin"].kind, "iol")
        self.assertEqual(im["/opt/unetlab/addons/iol/lib/libcrypto.so.4"].kind, "iol-lib")
        self.assertEqual(im["/opt/unetlab/addons/dynamips/c7200-adv.image"].kind, "dynamips")
        self.assertEqual(im["/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2"].info["used_by"], 1)
        lic = by_path(self.plan.licences)["/opt/unetlab/addons/iol/bin/iourc"]
        self.assertEqual(lic.kind, "iourc")
        self.assertNotIn("0123456789abcdef", repr(self.plan.to_dict()))

    def test_definitions_templates_icons(self):
        d = by_path(self.plan.definitions)
        self.assertTrue(d["/opt/unetlab/html/templates/intel/mycustom.yml"].info["custom"])
        self.assertFalse(d["/opt/unetlab/html/templates/intel/vios.yml"].info["custom"])
        self.assertIn("/opt/unetlab/html/templates/amd/vios.yml", d)
        self.assertEqual(d["/opt/unetlab/html/includes/custom_templates.yml"].info["names"], ["mycustom"])
        self.assertEqual(d["/opt/unetlab/html/images/icons/Router.png"].info["used_by"], 2)
        self.assertEqual(d["/opt/unetlab/html/images/icons/Server.png"].info["used_by"], 1)
        self.assertTrue(any("Switch.png" in w for w in self.plan.warnings))      # used by a lab, not on the server

    def test_accounts_and_pods(self):
        acc = {i.name: i for i in self.plan.accounts if i.kind == "account"}
        self.assertEqual(set(acc), {"admin", "bob"})
        self.assertEqual(acc["admin"].info["hash_kind"], "sha256-unsalted")
        self.assertEqual(acc["admin"].info["pod"], 0)
        self.assertEqual(acc["bob"].info["folder"], "/Bob")
        self.assertEqual(acc["bob"].info["expiration"], 1767225600)
        self.assertIn("password", acc["admin"].secret)
        self.assertIn("cookie", acc["admin"].secret)
        pods = {i.info["pod"]: i for i in self.plan.pods}
        self.assertEqual(pods[0].info["username"], "admin")
        self.assertEqual(pods[0].info["lab_id"], L1)
        self.assertIn(1, pods)
        self.assertTrue(any("html5" in c["name"] for c in self.plan.cannot_carry))

    def test_containers_with_writable_layer(self):
        imgs = {i.name: i for i in self.plan.containers if i.kind == "image"}
        self.assertEqual(imgs["eve-gui-server:latest"].size, 3000)
        ctr = [i for i in self.plan.containers if i.kind == "container"][0]
        self.assertEqual((ctr.info["lab_id"], ctr.info["pod"], ctr.info["node"]), (L1, 0, 3))
        self.assertEqual(ctr.info["files"], 1)
        self.assertEqual(ctr.info["cap_add"], ["NET_ADMIN"])

    def test_host_networking(self):
        br = {i.name: i for i in self.plan.hostnet if i.kind == "bridge"}
        self.assertEqual(br["pnet0"].info["cards"], ["eth0"])
        self.assertTrue(br["pnet0"].info["management"])
        self.assertEqual(br["pnet0"].info["address"], "192.168.10.222")
        self.assertFalse(br["pnet1"].info["management"])
        self.assertEqual(br["pnet0"].info["used_by"], [{"lab": "/opt/unetlab/labs/Owner/router-lab.unl", "network": 2}])
        self.assertEqual(len(br["pnet1"].info["used_by"]), 1)
        self.assertIn("pnet9", br)
        self.assertTrue([i for i in self.plan.hostnet if i.kind == "firewall-rules"])

    def test_settings(self):
        kinds = {}
        for i in self.plan.settings:
            kinds.setdefault(i.kind, []).append(i)
        self.assertEqual(kinds["cpu-vendor"][0].info["vendor"], "intel")
        q = {i.info["version"]: i for i in kinds["qemu-version"]}
        self.assertEqual(q["4.1.0"].info["used_by"], 1)
        self.assertEqual(q["6.0.0"].info["used_by"], 1)
        self.assertEqual(kinds["hostname"][0].info["hostname"], "eve-ng")
        self.assertIn("net.ifnames=0", kinds["boot-options"][0].info["cmdline"])
        self.assertEqual(len(kinds["docker-settings"]), 2)
        self.assertTrue(any(i.name.startswith("cpulimit") for i in kinds["service"]))
        self.assertEqual(kinds["console-types"][0].info, {"telnet": 3, "rdp": 1, "vnc": 1, "default": 3})
        self.assertTrue(kinds["ssh-host-key"])

    def test_owner_files(self):
        own = by_path(self.plan.owner_files)
        self.assertEqual(own["/home/eve/project"].kind, "folder")
        self.assertIn("/root/.bash_history", own)
        self.assertIn("/opt/mytools", own)
        self.assertNotIn("/root/eve_ng_db.sql", own)                  # read as the accounts
        self.assertFalse([p for p in own if p.startswith("/var/lib/twinax")])   # an EVE server holds no twinax of its own (A7)


class EveOtherSources(unittest.TestCase):
    def tree(self, files):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for rel, data in files.items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data.encode() if isinstance(data, str) else data)
        return d

    def test_extracted_backup(self):
        src = common.Source(FIX)
        d = self.tree({"eve_ng_db.sql": src.read_text("/root/eve_ng_db.sql"),
                       "labs/a.unl": f'<lab name="a" id="{L1}"><topology/></lab>',
                       "data/state.json": "{}",
                       "addons/qemu/x-1/hda.qcow2": src.read_bytes("/opt/unetlab/addons/qemu/win-10/hda.qcow2")})
        plan = common.scan(d)
        self.assertEqual(plan.platform, "eve")
        self.assertEqual([i.info["id"] for i in plan.labs if i.kind == "lab"], [L1])
        self.assertEqual({i.name for i in plan.accounts if i.kind == "account"}, {"admin", "bob"})
        self.assertIn("/addons/qemu/x-1/hda.qcow2", by_path(plan.images))
        self.assertIn("/data/state.json", by_path(plan.owner_files))

    def test_database_files_without_a_dump(self):
        d = self.tree({"opt/unetlab/labs/a.unl": f'<lab name="a" id="{L1}"/>',
                       "var/lib/mysql/eve_ng_db/users.ibd": b"\0" * 64})
        plan = common.scan(d)
        db = [i for i in plan.accounts if i.kind == "database-files"]
        self.assertEqual(db[0].path, "/var/lib/mysql/eve_ng_db")
        self.assertTrue(any("dump" in w for w in plan.warnings))
        # 12-11, PNETLab proof: it said a private database server would read them while nothing did. Now the copy step's
        # hook does (rawdb.py); the list says so, what it lacks until then, and the dump command as the other way
        w = next(w for w in plan.warnings if "database's own files" in w)
        self.assertIn("mysqldump --defaults-file=/etc/mysql/debian.cnf --complete-insert --databases eve_ng_db > /root/eve_ng_db.sql", w)
        self.assertIn("the copy (--do) reads them", w)
        # live 12-11: guestmount --ro alone leaves the mount writable to the kernel; the advice names -o ro for it
        self.assertTrue([w for w in plan.warnings if "guestmount --ro -o ro" in w])

    DUMP = ("CREATE TABLE `users` (\n  `username` varchar(64),\n  `password` varchar(64)\n) ENGINE=InnoDB;\n"
            "INSERT INTO `users` (`username`, `password`) VALUES ('admin','x'),('bob','y');\n")

    def test_database_files_read_by_the_copy_steps_server(self):
        d = self.tree({"opt/unetlab/labs/a.unl": f'<lab name="a" id="{L1}"/>',
                       "var/lib/mysql/eve_ng_db/users.ibd": b"\0" * 64})
        asked = []
        plan = common.scan(d, raw_db=lambda datadir, db: asked.append((datadir, db)) or self.DUMP)
        self.assertEqual(asked, [(os.path.join(os.path.realpath(d), "var/lib/mysql"), "eve_ng_db")])
        self.assertEqual({i.name for i in plan.accounts if i.kind == "account"}, {"admin", "bob"})
        self.assertFalse([w for w in plan.warnings if "eve_ng_db" in w])

    def test_an_old_dump_beside_newer_database_files(self):
        """Review 12-11 item 8: a dump left weeks ago won over the files silently; accounts made since did not come."""
        d = self.tree({"opt/unetlab/labs/a.unl": f'<lab name="a" id="{L1}"/>', "root/eve_ng_db.sql": self.DUMP,
                       "var/lib/mysql/eve_ng_db/users.ibd": b"\0" * 64})
        old = os.path.join(d, "root/eve_ng_db.sql")
        os.utime(old, (1_700_000_000, 1_700_000_000))
        plan = common.scan(d)
        self.assertTrue([w for w in plan.warnings if "is older than the database's own files" in w])
        self.assertEqual({i.name for i in plan.accounts if i.kind == "account"}, {"admin", "bob"})   # the dump still lists
        newer = self.DUMP.replace("('admin','x'),('bob','y')", "('admin','x'),('bob','y'),('carol','z')")
        plan = common.scan(d, raw_db=lambda *_: newer)
        self.assertEqual({i.name for i in plan.accounts if i.kind == "account"}, {"admin", "bob", "carol"})
        os.utime(old, None)                                               # a fresh dump: it is used, the files are not
        os.utime(os.path.join(d, "var/lib/mysql/eve_ng_db/users.ibd"), (1_700_000_000, 1_700_000_000))
        asked = []
        plan = common.scan(d, raw_db=lambda *a: asked.append(a) or newer)
        self.assertEqual(asked, [])
        self.assertFalse([w for w in plan.warnings if "is older than" in w])

    def test_database_files_the_server_could_not_read(self):
        d = self.tree({"opt/unetlab/labs/a.unl": f'<lab name="a" id="{L1}"/>',
                       "var/lib/mysql/eve_ng_db/users.ibd": b"\0" * 64})
        for hook, said in ((lambda *_: (_ for _ in ()).throw(RuntimeError("no mysql 8.0.46 server could be had")), "8.0.46"),
                           (lambda *_: "-- an empty dump\n", "holds no account")):
            plan = common.scan(d, raw_db=hook)
            w = next(w for w in plan.warnings if "eve_ng_db" in w)
            self.assertIn(said, w)
            self.assertIn("--databases eve_ng_db > /root/eve_ng_db.sql", w)       # the other way, every time
            self.assertFalse([i for i in plan.accounts if i.kind == "account"])
            self.assertEqual(len(plan.accounts_unread), 1)    # both end the copy in error (round 3, item 2: no account too)

    def test_a_failed_read_of_newer_files_keeps_the_older_dump_and_says_so(self):
        """Review 12-11 round 3, item 3: the older dump's accounts come, the run ends in error, and says which."""
        d = self.tree({"opt/unetlab/labs/a.unl": f'<lab name="a" id="{L1}"/>', "root/eve_ng_db.sql": self.DUMP,
                       "var/lib/mysql/eve_ng_db/users.ibd": b"\0" * 64})
        os.utime(os.path.join(d, "root/eve_ng_db.sql"), (1_700_000_000, 1_700_000_000))
        plan = common.scan(d, raw_db=lambda *_: (_ for _ in ()).throw(RuntimeError("no server")))
        self.assertEqual({i.name for i in plan.accounts if i.kind == "account"}, {"admin", "bob"})
        self.assertEqual(len(plan.accounts_unread), 1)
        self.assertIn("those made after it are not here", plan.accounts_unread[0])
        w = next(w for w in plan.warnings if "could not be read" in w)    # round 4, item 1: the warning says it too
        self.assertIn("the accounts come from the older", w)
        self.assertNotIn("they do not come", w)

    def test_a_dump_taken_just_before_the_servers_own_flush_is_read(self):
        """Review 12-11 round 4, item 4: InnoDB writes its pages after a fresh dump; the dump is read, said, no raw read."""
        d = self.tree({"opt/unetlab/labs/a.unl": f'<lab name="a" id="{L1}"/>', "root/eve_ng_db.sql": self.DUMP,
                       "var/lib/mysql/eve_ng_db/users.ibd": b"\0" * 64})
        os.utime(os.path.join(d, "root/eve_ng_db.sql"), (1_700_000_000, 1_700_000_000))
        os.utime(os.path.join(d, "var/lib/mysql/eve_ng_db/users.ibd"), (1_700_000_060, 1_700_000_060))
        asked = []
        plan = common.scan(d, raw_db=lambda *a: asked.append(a) or "")
        self.assertEqual(asked, [])
        self.assertEqual(plan.accounts_unread, [])
        self.assertEqual({i.name for i in plan.accounts if i.kind == "account"}, {"admin", "bob"})
        self.assertTrue([w for w in plan.warnings if "changed up to 60 s after" in w])

    def test_each_platform_reads_its_own_database_first(self):
        """Review 12-11 round 4 item 5 + round 5 item 2: a PNETLab disk that also keeps an eve_ng_db folder read the wrong
        one, and a failed read of its own fell through to EVE-NG's tables. Only its own is asked, and nothing else comes."""
        import shutil, tempfile
        d = os.path.join(tempfile.mkdtemp(), "pnet")
        self.addCleanup(shutil.rmtree, os.path.dirname(d))
        shutil.copytree(os.path.join(os.path.dirname(__file__), "..", "movein-fixtures", "pnetlab"), d)
        os.remove(os.path.join(d, "root", "pnetlab_db.sql"))
        for db in ("pnetlab_db", "eve_ng_db"):
            os.makedirs(os.path.join(d, "var/lib/mysql", db))
            with open(os.path.join(d, "var/lib/mysql", db, "users.ibd"), "wb") as f:
                f.write(b"\0" * 64)
        asked = []
        plan = common.scan(d, raw_db=lambda datadir, db: asked.append(db) or self.DUMP)   # EVE's rows, should it be read
        self.assertEqual(plan.platform, "pnetlab")
        self.assertEqual(asked, ["pnetlab_db"])
        asked.clear()
        plan = common.scan(d, raw_db=lambda datadir, db: asked.append(db) or "-- no users\n")
        self.assertEqual(asked, ["pnetlab_db"])                       # its own failed: never EVE-NG's after it
        self.assertFalse([i for i in plan.accounts if i.kind == "account"])
        self.assertEqual(len(plan.accounts_unread), 1)
        # round 6, item 2: an EVE-NG dump left on it (older, then newer than the folder) is never read as its accounts
        with open(os.path.join(d, "root", "eve_ng_db.sql"), "w") as f:      # EVE-NG's: its marker table, pods
            f.write(self.DUMP + "CREATE TABLE `pods` (\n  `id` int\n) ENGINE=InnoDB;\n")
        for when in (1_700_000_000, 4_000_000_000):
            os.utime(os.path.join(d, "root", "eve_ng_db.sql"), (when, when))
            asked.clear()
            plan = common.scan(d, raw_db=lambda datadir, db: asked.append(db) or "-- no users\n")
            self.assertEqual(asked, ["pnetlab_db"], when)
            self.assertFalse([i for i in plan.accounts if i.kind == "account"], when)
            self.assertEqual(len(plan.accounts_unread), 1, when)

class DynamipsFlashNames(unittest.TestCase):
    """Full review 12-06, C17: Dynamips keeps a 2600's flash as <name>_flash0 / _flash1 (its own source); both importers
    left them out, so a router imported from EVE-NG or GNS3 lost its flash (a VLAN database of an NM-16ESW lives there)."""

    def test_both_importers_carry_flash0_and_flash1(self):
        import movein.eve as eve
        for n in ("c2600_i1_flash0", "c2600_i1_flash1", "c7200_i3_bootflash", "c3725_i2_disk0"):
            self.assertTrue(eve.FLASH.match(n), n)
        src = open(os.path.join(os.path.dirname(eve.__file__), "gns3.py"), encoding="utf-8").read()
        self.assertIn('"_flash0", "_flash1"', src)

if __name__ == "__main__":
    unittest.main()


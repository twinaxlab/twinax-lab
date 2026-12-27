"""Lane L6e wiring in the shared files: the service loads the routes, the agent offers its routes on its paired listener,
the image list and removal see twinax's image folder, and a held device's start waits (live.power)."""
import json, ast, os, sys, tempfile, threading, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "agent"))
with patch("os.makedirs"):
    import core
import imagepaths  # noqa: E402
import pairing  # noqa: E402


class Wiring(unittest.TestCase):
    def test_the_service_loads_the_feature(self):
        with open(os.path.join(ROOT, "twinax.py"), encoding="utf-8") as f:
            src = f.read()
        loop = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.For) and isinstance(n.iter, ast.Tuple))
        self.assertIn("l6e_imagecommit", [e.value for e in loop.iter.elts])

    def test_the_agent_offers_its_routes_on_the_master_only_listener(self):
        with tempfile.TemporaryDirectory() as d:
            extra = {("POST", "/l6e/info"): lambda b, cn: (200, {}), ("POST", "/master"): "never"}
            got = {}
            with patch.object(pairing, "_serve", lambda d, port, host, routes, client_ca=None: got.update(routes) or routes):
                pairing.master_server(d, lambda a: None, extra=extra)
            self.assertIn(("POST", "/l6e/info"), got)
            self.assertNotEqual(got[("POST", "/master")], "never")                 # a built-in route is never replaced
        import twinax_agent
        seen = {}
        fake = types.SimpleNamespace(d="/x", link=types.SimpleNamespace(follow=lambda a: None), capture_dev=None, port_counters=None, gate=None,
                                     launcher=types.SimpleNamespace(root=tempfile.mkdtemp(), lock=threading.Lock(), states={}, want={},
                                                                    workdir=lambda lab, node: "/nonexistent"))
        with patch.object(twinax_agent.pairing, "master_server", lambda *a, **kw: seen.update(kw) or (_ for _ in ()).throw(OSError("no port"))):
            twinax_agent.Agent.serve_master(fake)
        self.assertEqual(sorted(p for _, p in seen["extra"] if p.startswith("/l6e/")), ["/l6e/drop", "/l6e/edit", "/l6e/fetch", "/l6e/flatten", "/l6e/info"])   # L6g adds its own

    def test_the_image_list_and_removal_see_twinax_folder(self):
        with tempfile.TemporaryDirectory() as d:
            for p in (f"{d}/new/qemu/vios-15.6-R1", f"{d}/new/qemu/vios-x.l6e-part", f"{d}/old/qemu/vios-15.6", f"{d}/old/qemu/vios-15.6-R1"):
                os.makedirs(p)
                open(f"{p}/virtioa.qcow2", "wb").close()
            with patch.object(imagepaths, "IMAGES_ROOT", f"{d}/new"), patch.object(core, "ADDONS", f"{d}/old"), \
                    patch.object(core, "running_rows", lambda strict=False: []):
                names = [i["name"] for i in core.images_installed() if i["type"] == "qemu"]
                self.assertEqual(names, ["vios-15.6-R1", "vios-15.6"])            # listed once, the unfinished one never
                os.makedirs(f"{d}/new/qemu/test-1.0(1)")                          # a name no start takes: the list says so, and what
                open(f"{d}/new/qemu/test-1.0(1)/hda.qcow2", "wb").close()
                self.assertEqual({i["name"]: "rename it" in i.get("bad_name", "") for i in core.images_installed()},     # to do (BD3-03)
                                 {"vios-15.6-R1": False, "vios-15.6": False, "test-1.0(1)": True})
                core.image_delete({"type": "qemu", "name": "vios-15.6-R1"})
                self.assertFalse(os.path.exists(f"{d}/new/qemu/vios-15.6-R1"))
                self.assertTrue(os.path.exists(f"{d}/old/qemu/vios-15.6-R1"))

    def test_a_folder_a_failed_download_left_is_no_image_and_goes(self):
        """G5 12-24: every pull from the index failed and left its folder empty; the list and the store called it installed."""
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            for n in ("vsrxng-24.4R1.9", "vios-15.6", "notes-1"):
                os.makedirs(f"{d}/new/qemu/{n}")
            open(f"{d}/new/qemu/vios-15.6/virtioa.qcow2", "wb").close()
            open(f"{d}/new/qemu/notes-1/readme.txt", "wb").close()                 # notes only: no image either
            item = {"id": 7, "type": "qemu", "name": "vsrxng-24.4R1.9", "metadata": {"install_path": f"{d}/new/qemu/vsrxng-24.4R1.9/"}}
            with patch.object(imagepaths, "IMAGES_ROOT", f"{d}/new"), patch.object(core, "ADDONS", f"{d}/old"), \
                    patch.object(core, "jobs", {}):
                self.assertEqual([i["name"] for i in core.images_installed()], ["vios-15.6"])
                fail = subprocess.Popen(["false"]); fail.wait()
                core.jobs["1-qemu-7"] = {"proc": fail, "type": "qemu", "image_id": 7, "name": item["name"], "log": f"{d}/log",
                                         "started": 0, "total": 0, "path": core.installed_path(item)}
                self.assertFalse(core.store_jobs()[0]["ok"])
                self.assertFalse(os.path.exists(f"{d}/new/qemu/vsrxng-24.4R1.9"))   # gone: the next pull starts clean
                core.store_jobs()                                                   # a second read: nothing to remove, no error
                os.makedirs(f"{d}/new/qemu/vsrxng-24.4R1.9")                        # a pull again: its folder is empty at first
                again = subprocess.Popen(["sleep", "30"])
                try:
                    core.jobs["2-qemu-7"] = {**core.jobs["1-qemu-7"], "proc": again, "path": f"{d}/new/qemu/vsrxng-24.4R1.9"}   # an upload's: no "/"
                    core.jobs["1-qemu-7"].pop("swept")                              # even a first read of the old failure
                    core.store_jobs()
                    self.assertTrue(os.path.isdir(f"{d}/new/qemu/vsrxng-24.4R1.9"))  # leaves the running pull's folder alone
                finally:
                    again.kill(); again.wait()
                self.assertTrue(os.path.isfile(f"{d}/new/qemu/vios-15.6/virtioa.qcow2"))


    def test_an_image_a_stopped_devices_disk_lies_on_is_kept(self):
        """Recheck 10: deleting it left every stopped device made from it with a disk that cannot be read."""
        import qcow2
        lab = "0957e958-ea2f-40a4-abbc-cdacfd553eca"
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(f"{d}/new/qemu/vios-1"); os.makedirs(f"{d}/labs/{lab}/3")
            with open(f"{d}/new/qemu/vios-1/hda.qcow2", "wb") as f:
                f.truncate(1 << 20)
            qcow2.create_overlay(f"{d}/labs/{lab}/3/hda.qcow2", f"{d}/new/qemu/vios-1/hda.qcow2", "raw", 1 << 20)
            with patch.object(imagepaths, "IMAGES_ROOT", f"{d}/new"), patch.object(core, "ADDONS", f"{d}/old"), patch.object(imagepaths, "AGENT_LABS", f"{d}/labs"), \
                    patch.object(core, "running_rows", lambda strict=False: []), \
                    patch.object(core, "lab_paths", lambda want=None: {i: "/PFE/d.yaml" for i in want}):
                with self.assertRaises(core.Fail) as e:
                    core.image_delete({"type": "qemu", "name": "vios-1"})
                self.assertEqual((e.exception.code, e.exception.msg), (409, "1 device needs that image (lab PFE/d): wipe or delete those devices first"))
                for node in ("3", "4"):                                    # a device's synced copy is the same device (12-10: 4 for 2)
                    os.makedirs(f"{d}/data/cluster/sync/{lab}/{node}", exist_ok=True)
                    qcow2.create_overlay(f"{d}/data/cluster/sync/{lab}/{node}/hda.qcow2", f"{d}/new/qemu/vios-1/hda.qcow2", "raw", 1 << 20)
                os.makedirs(f"{d}/labs/{lab}/4")
                qcow2.create_overlay(f"{d}/labs/{lab}/4/hda.qcow2", f"{d}/new/qemu/vios-1/hda.qcow2", "raw", 1 << 20)
                with patch.object(core, "DATA", f"{d}/data"), self.assertRaises(core.Fail) as e:
                    core.image_delete({"type": "qemu", "name": "vios-1"})
                self.assertTrue(e.exception.msg.startswith("2 devices need that image"), e.exception.msg)
                for node in ("3", "4"):
                    os.remove(f"{d}/data/cluster/sync/{lab}/{node}/hda.qcow2")
                os.remove(f"{d}/labs/{lab}/4/hda.qcow2")
                import store                                               # an upload that replaces it: the same (recheck 11)
                meta = f"{d}/meta"
                with patch.object(store, "core", core), patch.object(store, "Fail", core.Fail), patch.object(store, "_upload_meta", lambda u: ("", meta, {"kind": "qemu", "files": []})), patch.object(store, "_verify_upload", lambda *a: None), \
                        patch.object(store, "_upload_target", lambda data: f"{d}/new/qemu/vios-1"), self.assertRaises(core.Fail) as e:
                    store.finish_upload(types.SimpleNamespace(user={"role": "admin", "username": "a"}, body={"id": "x", "replace": True}))
                self.assertIn("needs that image", e.exception.msg)
                os.remove(f"{d}/labs/{lab}/3/hda.qcow2")
                core.image_delete({"type": "qemu", "name": "vios-1"})
            self.assertFalse(os.path.exists(f"{d}/new/qemu/vios-1"))

    def test_an_image_a_set_aside_labs_disk_lies_on_is_kept(self):
        """Final list 65: a lab whose file is away has its folder set aside in labs-gone for a week; its disks were not looked
        at, so its image could be deleted and, back, its devices' disks had lost their base."""
        import qcow2
        lab = "0957e958-ea2f-40a4-abbc-cdacfd553eca"
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(f"{d}/new/qemu/vios-1"); os.makedirs(f"{d}/agent/labs"); os.makedirs(f"{d}/agent/labs-gone/{lab}-1765000000/3")
            with open(f"{d}/new/qemu/vios-1/hda.qcow2", "wb") as f:
                f.truncate(1 << 20)
            for disk in ("hda", "hdb"):                                     # two disks of one device: one device
                qcow2.create_overlay(f"{d}/agent/labs-gone/{lab}-1765000000/3/{disk}.qcow2", f"{d}/new/qemu/vios-1/hda.qcow2", "raw", 1 << 20)
            with patch.object(imagepaths, "IMAGES_ROOT", f"{d}/new"), patch.object(core, "ADDONS", f"{d}/old"), \
                    patch.object(imagepaths, "AGENT_LABS", f"{d}/agent/labs"), patch.object(core, "DATA", f"{d}/data"), \
                    patch.object(core, "running_rows", lambda strict=False: []), patch.object(core, "lab_paths", lambda want=None: {}):
                with self.assertRaises(core.Fail) as e:
                    core.image_delete({"type": "qemu", "name": "vios-1"})
                self.assertEqual(e.exception.code, 409)
                self.assertIn("1 device needs that image", e.exception.msg)
                self.assertIn("a lab whose file is away", e.exception.msg)
                for disk in ("hda", "hdb"):
                    os.remove(f"{d}/agent/labs-gone/{lab}-1765000000/3/{disk}.qcow2")
                core.image_delete({"type": "qemu", "name": "vios-1"})
            self.assertFalse(os.path.exists(f"{d}/new/qemu/vios-1"))

    def test_a_deleted_labs_left_disks_keep_no_image(self):
        """Live on ar23: a deleted lab's folder goes to labs-gone/<lab>-left-<time>, kept a week and never used again; its disks
        counted as a device's, so the image of a deleted lab could not be deleted for a week. One set aside while its file is
        away still keeps it, also beside a left one of the same lab."""
        import qcow2
        lab = "0957e958-ea2f-40a4-abbc-cdacfd553eca"
        with tempfile.TemporaryDirectory() as d:
            gone = f"{d}/agent/labs-gone"
            for p in (f"{d}/new/qemu/vios-1", f"{d}/agent/labs", f"{gone}/{lab}-left-1765000000/3", f"{gone}/{lab}-1765000001/3"):
                os.makedirs(p)
            with open(f"{d}/new/qemu/vios-1/hda.qcow2", "wb") as f:
                f.truncate(1 << 20)
            for at in ("left-1765000000", "1765000001"):
                qcow2.create_overlay(f"{gone}/{lab}-{at}/3/hda.qcow2", f"{d}/new/qemu/vios-1/hda.qcow2", "raw", 1 << 20)
            with patch.object(imagepaths, "IMAGES_ROOT", f"{d}/new"), patch.object(core, "ADDONS", f"{d}/old"), \
                    patch.object(imagepaths, "AGENT_LABS", f"{d}/agent/labs"), patch.object(core, "DATA", f"{d}/data"), \
                    patch.object(core, "running_rows", lambda strict=False: []), patch.object(core, "lab_paths", lambda want=None: {}):
                with self.assertRaises(core.Fail) as e:
                    core.image_delete({"type": "qemu", "name": "vios-1"})
                self.assertIn("1 device needs that image", e.exception.msg)
                # the agent's own sweep set a deleted lab aside (the server could not at the delete: busy agent, a save point under
                # way): no "-left-" in that name, only the server's note says the lab was deleted (review of ar24)
                os.makedirs(f"{d}/data/cluster")
                for note, refused in (('{"ids": [], "gone": {"%s": 1}, "deleted": {}}' % lab, True), ('{"ids": [], "gone": {}, "deleted": {}}', True),
                                      ('{"ids": [], "gone": {"%s": 1}, "deleted": {"%s": 1}}' % (lab, lab), True), ("{cut", True), ('{"ids": [], "deleted": 7}', True),
                                      ('{"ids": [], "gone": {}, "deleted": {"%s": 1}}' % lab, False)):
                    with open(f"{d}/data/cluster/labs-seen.json", "w") as f:
                        f.write(note)
                    with self.subTest(note=note):
                        if refused:
                            self.assertRaises(core.Fail, core.image_delete, {"type": "qemu", "name": "vios-1"})
                        else:
                            core.image_delete({"type": "qemu", "name": "vios-1"})
            self.assertFalse(os.path.exists(f"{d}/new/qemu/vios-1"))

    def test_a_disk_the_host_agent_made_keeps_its_image_too(self):
        """Recheck 12: the agent's disks name its own link to the image (launcher._overlay), not the server's file."""
        import qcow2
        lab = "0957e958-ea2f-40a4-abbc-cdacfd553eca"
        for store_dir, base in (("new", "hda.qcow2"), ("new", "hda.qcow2.plain"), ("old", "hda.qcow2")):
            with self.subTest(store_dir=store_dir, base=base), tempfile.TemporaryDirectory() as d:
                for p in (f"{d}/{store_dir}/qemu/vios-1", f"{d}/images/qemu/vios-1", f"{d}/labs/{lab}/3"):
                    os.makedirs(p)
                with open(f"{d}/images/qemu/vios-1/{base}", "wb") as f:
                    f.truncate(1 << 20)
                qcow2.create_overlay(f"{d}/labs/{lab}/3/hda.qcow2", f"{d}/images/qemu/vios-1/{base}", "raw", 1 << 20)
                known, aside = {lab: "/d.yaml"}, set()
                os.makedirs(f"{d}/data/cluster")
                def seen(*ids, **more):
                    with open(f"{d}/data/cluster/labs-seen.json", "w") as f:
                        json.dump({"ids": ids, **more}, f)
                with patch.object(imagepaths, "IMAGES_ROOT", f"{d}/new"), patch.object(core, "ADDONS", f"{d}/old"), patch.object(core, "DATA", f"{d}/data"), \
                        patch.object(imagepaths, "AGENT_LABS", f"{d}/labs"), \
                        patch.object(core, "lab_paths", lambda want=None: known), patch.object(core, "set_aside_lab_ids", lambda: aside):
                    with self.assertRaises(core.Fail):
                        core.image_free("vios-1")
                    core.image_free("vios-2")                              # not here: that is how a missing image is put back
                    known.clear()
                    with self.assertRaises(core.Fail):                     # the server's kept list cannot be read (recheck 13)
                        core.image_free("vios-1")
                    seen(lab)
                    with self.assertRaises(core.Fail):                     # one walk missed the lab: the server still keeps it
                        core.image_free("vios-1")
                    seen("another", gone={lab: 1.0})
                    with self.assertRaises(core.Fail) as away:             # its file has been missing for 15 min: kept a week
                        core.image_free("vios-1")
                    self.assertIn("a lab whose file is away", away.exception.msg)
                    seen()
                    core.image_free("vios-1")                              # its lab was deleted: the folder goes by itself
                    aside.add(lab)
                    with self.assertRaises(core.Fail):                     # set aside by a restore: it may come back
                        core.image_free("vios-1")

    def test_a_held_device_waits_in_live_power(self):
        with open(os.path.join(ROOT, "live.py"), encoding="utf-8") as f:
            src = f.read()
        run = src[src.index("def power(action, done_state):"):]
        run = run[:run.index("fresh = action ==")]
        self.assertIn('sys.modules.get("l6e_imagecommit")', run)
        self.assertIn("refuse_held(lab, lab_id, nodes, action, by)", run)


if __name__ == "__main__":
    unittest.main()

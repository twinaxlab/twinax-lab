"""The last auditor's findings: a wipe and its snapshots (F-18), IOL and a machine with no key (F-26), a saved container archive (F-28)."""
import json, os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "agent")]
import own_modules
OWN = own_modules.Own()
with patch.dict(os.environ, TWINAX_CLUSTER_TEST="1"):            # imported beside core it would start the service's controller
    import cluster
with patch("os.makedirs"):
    import cfgrunner, core, autoplace, clusterstate as cs, getimage, labs, snapshots, store
setUpModule, tearDownModule = OWN.done()


class Tmp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name


class Wiped(Tmp):
    def test_only_what_went_with_the_disks_leaves_the_list(self):
        md, dev = self.d + "/meta", self.d + "/dev"
        for p in (md, dev):
            os.makedirs(p)
        for name, kind in (("a", "qemu"), ("sp-1", "qemu"), ("before", "empty"), ("cfg", "files")):
            with open(f"{md}/{name}.json", "w") as f:
                json.dump({"name": name, "kind": kind, "created": 1}, f)
        there = ["x.qcow2"]
        with patch.object(snapshots, "meta_dir", lambda lab, n: md), patch.object(snapshots, "node_dir", lambda *a: dev), \
                patch.object(snapshots, "disks", lambda d: there):
            snapshots.wiped(0, "L", 1)
            self.assertEqual(len(os.listdir(md)), 4)                     # its disks are still here: nothing goes
            there.clear()
            snapshots.wiped(0, "L", 1)
            snapshots.wiped(0, "L", 1)                                   # twice is once
            self.assertEqual(sorted(os.listdir(md)), ["before.json", "cfg.json"])


class IolKey(Tmp):
    def test_a_machine_without_a_key_is_left_out_before_a_start_fails_there(self):
        ctl = cluster.Controller(self.d + "/c")
        ctl.iourc = self.d + "/iourc"
        for i, host in (("m1", "with"), ("m2", "without")):
            ctl.store.upsert(cs.Member(id=i, name=i, addr="10.0.0.1", state="healthy", caps={"iol": True, "hostname": host, "ram_mb": 8000}, last_seen=0))
        marks = lambda: {m["id"]: m["no_iol_key"] for m in ctl.pool_members() if m["id"] != "master"}
        self.assertEqual(marks(), {"m1": False, "m2": False})             # no key for any machine: nothing to go by, each is tried
        with open(ctl.iourc, "w") as f:
            f.write("[license]\nsome-old-computer = 0123456789abcdef;\n")
        self.assertEqual(marks(), {"m1": False, "m2": False})             # a key of none of these machines says nothing either
        with open(ctl.iourc, "a") as f:
            f.write("with = 0123456789abcdef;\n")
        self.assertEqual(marks(), {"m1": False, "m2": True})

    def test_the_planner_goes_by_it_and_a_pin_is_still_tried(self):
        m = lambda i, free, no: {"id": i, "name": i, "state": "healthy", "free_mb": free, "total_mb": 16000, "caps": {"iol": True, "kvm": True}, "load": 0, "no_iol_key": no}
        dev = {"node": 1, "name": "R1", "type": "iol", "ram": 512, "image": "x.bin"}
        ms = [m("keyed", 6000, False), m("roomy", 15000, True)]
        self.assertEqual(autoplace.plan([dev], ms)[0], {1: "keyed"})
        self.assertEqual(autoplace.plan([dev], ms, pins={1: "roomy"})[0], {1: "roomy"})
        self.assertIn("not roomy, which has no IOL licence key", autoplace.plan([dev], [m("keyed", 100, False), ms[1]])[1][1])


class SavedArchive(unittest.TestCase):
    def test_an_uploaded_image_of_that_name_and_version_is_the_types_image(self):
        g = {"how": "pull", "image": "quay.io/frrouting/frr:10.2.1", "digest": "sha256:aa"}
        have = lambda e: getimage._in_store(g, types.SimpleNamespace(_read=lambda: {__import__("registry").parse(g["image"])["name"]: e}))
        self.assertTrue(have({"manifest": None, "config": "sha256:cc"}))
        self.assertTrue(have({"id": "sha256:aa", "manifest": "sha256:bb"}))
        self.assertFalse(have({"id": "sha256:dd", "manifest": "sha256:bb"}))       # pulled, and another image: still not it
        self.assertFalse(have(None))


class ArchiveFolders(Tmp):
    def test_the_labs_of_an_archive_keep_their_folders(self):
        import base64, io, zipfile
        z = io.BytesIO()
        lab = b"version: 1\nid: 11111111-2222-3333-4444-555555555555\nname: r\n"
        with zipfile.ZipFile(z, "w") as f:
            for n in ("CCNP/r1.yaml", "CCIE/week 1!/r2.yaml", "./top.yaml", ".hidden/x.yaml"):
                f.writestr(n, lab.replace(b"name: r", b"name: " + os.path.basename(n)[:-5].encode()))
        d = self.d + "/labs"
        os.makedirs(d + "/In")
        user = {"username": "ana", "folder": "/", "tenant": "0"}
        body = {"id": "a" * 32, "offset": 0, "last": True, "folder": "/In", "data": base64.b64encode(z.getvalue()).decode()}
        with patch.object(core, "LABS", d), patch.object(labs, "IMPORT_DIR", self.d + "/imp"), patch.object(labs, "may_change", lambda u: None), \
                patch.object(labs, "allowed", lambda *a: None), patch.object(labs, "own_like", lambda *a: None):
            got = labs.r_import(types.SimpleNamespace(user=user, body=body))
        self.assertEqual(got["imported"], ["/In/CCNP/r1.yaml", "/In/CCIE/week 1_/r2.yaml", "/In/top.yaml", "/In/hidden/x.yaml"])
        for p in got["imported"]:
            self.assertTrue(os.path.isfile(d + p), p)


class ChecksSignIn(unittest.TestCase):
    def test_a_saved_console_login_is_used_by_a_check(self):
        for template in ("mikrotik", "vyos", "nxosv9k", "vsrx"):
            for login, signs in (({"user": "admin", "password": "x"}, True), ({"user": None, "password": None}, False)):
                got = []
                with patch.object(cfgrunner.RUNNER, "d", types.SimpleNamespace(settings=lambda lab, n: login)), \
                        patch.object(cfgrunner, "command_at_prompt", lambda *a: got.append("signed in") or ""), \
                        patch.object(core, "console_io", lambda *a, **k: got.append("as it stands") or ""):
                    core.check_io("0", 1, "L", template, "show version", 3)
                self.assertEqual(got, ["signed in" if signs else "as it stands"], template)
        with patch.object(cfgrunner.RUNNER, "d", types.SimpleNamespace(settings=lambda lab, n: {"user": None, "password": None})):
            self.assertIsNone(cfgrunner.prompt_method("linux", True))


class Small(Tmp):
    def test_an_iol_switch_image_is_drawn_as_a_switch(self):
        import live
        images = {"i86bi-linux-l2-adventerprisek9-15.2d.bin": "", "i86bi-linux-l3-adventerprisek9-15.4.bin": ""}
        tpl = {"type": "iol", "options": {"ethernet": {"value": 1}, "icon": {"value": "Router-2D-Gen-White-S.svg"}, "image": {"value": "", "list": images}}}
        icon = lambda image, **op: live.build_nodes("iol", tpl, {"image": image, **op}, set(), 0)[0]["icon"]
        l2, l3 = images
        self.assertEqual(icon(l2), "Switch-2D-L3-Generic-S.svg")
        self.assertEqual(icon(l3), "Router-2D-Gen-White-S.svg")
        self.assertEqual(icon(l2, icon="Mine.svg"), "Mine.svg")

    def test_a_tag_with_capitals_is_taken_from_a_registry(self):
        ask = lambda q: store.docker_search(types.SimpleNamespace(q={"q": q}))
        self.assertEqual(ask("ghcr.io/owner/image:V1.0-RC")[0]["registry"], "ghcr.io")
        self.assertEqual(ask("ghcr.io:5000/owner/image")[0]["name"], "ghcr.io:5000/owner/image")

    def test_a_picture_cut_by_a_full_disk_leaves_no_file(self):
        import base64, topomaps
        class Full:
            def __init__(self, f):
                self.f = f
            def __enter__(self):
                return self
            def __exit__(self, *a):
                self.f.close()
            def write(self, data):
                raise OSError(28, "No space left on device")
        real = open
        fake = lambda p, mode="r", *a, **k: Full(real(p, mode)) if mode == "xb" else real(p, mode, *a, **k)
        with patch.object(topomaps, "open", fake, create=True), self.assertRaises(OSError):
            topomaps.add(self.d, "Floor", base64.b64encode(b"\x89PNG\r\n\x1a\nx").decode())
        self.assertEqual(os.listdir(self.d), [])

    def test_an_example_is_found_by_its_vendor(self):
        import catalogue
        with patch.object(catalogue, "load", lambda: {"labs": [{"id": "", "title": "R", "tags": ["Cisco", "OSPF"]}]}), patch.object(catalogue, "downloadable", lambda e: True):
            self.assertIn("Cisco", catalogue.r_list(None)["labs"][0]["words"])


if __name__ == "__main__":
    unittest.main()

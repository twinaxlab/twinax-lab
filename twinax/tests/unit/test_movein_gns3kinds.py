"""Moving in from any GNS3 setup (12-10): IOU, Dynamips, Docker, Frame Relay devices with what they saved; a portable project
(.gns3project) read as hostile input; a GNS3 server (2.2 or 3.x) asked for its export, its password never shown."""
import hashlib, io, json, os, shutil, stat, sys, tempfile, time, types, unittest, urllib.error, zipfile
from unittest.mock import patch

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path[:0] = [ROOT, os.path.join(ROOT, "agent")]
import labstore, qcow2, unl
from movein import gns3lab

R1, R2, D1, D2, FR, C1, Q1 = (f"1000000{i}-aaaa-4bbb-8ccc-00000000000{i}" for i in range(1, 8))
IOL, DYN = "i86bi-linux-l3.bin", "c3725.image"


def node(uid, typ, name, **props):
    return {"node_id": uid, "node_type": typ, "name": name, "x": 0, "y": 0, "properties": props}


def link(a, an, ap, b, bn, bp):
    return {"nodes": [{"node_id": a, "adapter_number": an, "port_number": ap}, {"node_id": b, "adapter_number": bn, "port_number": bp}]}


def put(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class Store:
    def __init__(self, have=(), fail=False):
        self.have, self.pulled, self.fail = list(have), [], fail

    def images(self):
        return self.have

    def pull(self, image, say):
        if self.fail:
            raise OSError("registry down")
        self.pulled.append(image)


class Kinds(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        room = patch.object(gns3lab.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=100 << 30))
        room.start()
        self.addCleanup(room.stop)
        self.proj, g = os.path.join(self.t, "GNS3/projects/p"), os.path.join(self.t, "GNS3/images")
        self.images, self.agent, self.labs = (os.path.join(self.t, d) for d in ("images", "agent", "labs"))
        os.makedirs(self.labs)
        os.makedirs(os.path.join(g, "QEMU"))
        put(os.path.join(g, "IOU", IOL), b"iol image")
        put(os.path.join(g, "IOS", DYN), b"dynamips image")
        pf = os.path.join(self.proj, "project-files")
        put(f"{pf}/iou/{R1}/nvram_00007", b"R1 nvram")
        put(f"{pf}/iou/{R1}/vlan.dat-00007", b"R1 vlans")
        put(f"{pf}/iou/{R1}/startup-config.cfg", b"hostname old\n")
        put(f"{pf}/iou/{R2}/startup-config.cfg", b"hostname R2\n")
        put(f"{pf}/dynamips/{D1}/c3725_i3_nvram", b"D1 nvram")
        put(f"{pf}/dynamips/{D1}/c3725_i3_rom", b"D1 rom")
        put(f"{pf}/dynamips/{D1}/configs/i3_startup-config.cfg", b"hostname D1\n")
        put(f"{pf}/docker/{C1}/etc/network/interfaces", b"auto eth0\n")
        put(f"{pf}/docker/{C1}/etc/network/.gns3_perms", b"0:0:0644")
        self.store = Store()
        self.topo = {"type": "topology", "name": "kinds", "topology": {
            "nodes": [node(R1, "iou", "R1", path=IOL, ethernet_adapters=2, serial_adapters=1, application_id=7, ram=512, nvram=256, use_default_iou_values=False,
                           md5sum=hashlib.md5(b"iol image").hexdigest()),
                      node(R2, "iou", "R2", path=IOL, ethernet_adapters=1, serial_adapters=0, application_id=8),
                      node(D1, "dynamips", "D1", platform="c3725", image=DYN, dynamips_id=3, slot0="GT96100-FE", slot1="NM-1FE-TX",
                           wic0="WIC-2T", wic1="WIC-1ENET", idlepc="0x60a6f1e0", ram=128),
                      node(D2, "dynamips", "D2", platform="c2691", image=DYN, dynamips_id=4),
                      node(FR, "frame_relay_switch", "FR", mappings={"1:102": "2:201"}),
                      node(C1, "docker", "C1", image="alpine:3.20", adapters=2, environment="A=1")],
            "links": [link(R1, 0, 1, C1, 1, 0), link(R1, 2, 0, FR, 0, 1), link(D1, 0, 17, FR, 0, 2), link(D1, 1, 0, R2, 0, 0)]}}
        self.save()

    def save(self):
        with open(os.path.join(self.proj, "p.gns3"), "w") as f:
            json.dump(self.topo, f)

    def project(self):
        p = gns3lab.Project(self.proj, template={}.get, run=lambda cmd: (0, ""), store=self.store)
        p.build()
        p.plan(self.images, self.agent)
        return p

    def bring(self, p):
        path = p.bring(self.images, self.agent, self.labs, say=lambda *_: None, held=lambda files: {})
        p.fetch_images(lambda *_: None)                           # as main does, once the lab is there
        return path

    def test_an_unreadable_startup_config_is_named_never_the_project_refused(self):
        """patch review 12-11: a config that passes the checks but cannot be opened is named; the project still comes."""
        from movein.common import Source
        real = Source.read_bytes
        def flaky(src, path, n=-1, offset=0):
            if path.endswith(f"{R2}/startup-config.cfg"):
                raise PermissionError(13, "Permission denied")
            return real(src, path, n, offset)
        with patch.object(Source, "read_bytes", flaky):
            p = self.project()
        self.assertIn("R2: its startup config startup-config.cfg could not be read (Permission denied): not brought", p.notes)
        self.assertEqual({e.get("name") for e in p.root.iter("node")}, {"R1", "R2", "D1", "FR", "C1"})

    def test_each_kind_comes_with_what_it_saved(self):
        p = self.project()
        path = self.bring(p)
        tree = labstore.tree(path)
        el = {e.get("name"): e for e in tree.getroot().iter("node")}
        self.assertEqual(set(el), {"R1", "R2", "D1", "FR", "C1"})
        r1, r2, d1, fr, c1 = (el[k] for k in ("R1", "R2", "D1", "FR", "C1"))
        self.assertEqual([r1.get(k) for k in ("type", "template", "image", "ethernet", "serial", "ram", "nvram")],
                         ["iol", "iol", IOL, "2", "1", "512", "256"])
        self.assertEqual((r2.get("ram"), r2.get("nvram")), ("256", "16"))       # GNS3's default: the image's own sizes, as it ran
        self.assertEqual([d1.get(k) for k in ("type", "template", "image", "slot1", "slot8", "idlepc")],
                         ["dynamips", "c3725", DYN, "NM-1FE-TX", "WIC-2T", "0x60a6f1e0"])
        self.assertIsNone(d1.get("slot0"))                       # the board's own ports: built into twinax's c3725
        self.assertIsNone(d1.get("slot9"))
        self.assertEqual((fr.get("type"), fr.get("dlcis")), ("frswitch", "1:102=2:201"))
        self.assertEqual((c1.get("type"), c1.get("image"), c1.get("ethernet")), ("docker", "alpine:3.20", "2"))
        lab = os.path.join(self.agent, p.root.get("id"))
        own = lambda e, f: open(os.path.join(lab, e.get("id"), f), "rb").read()
        n1, nd = int(r1.get("id")), int(d1.get("id"))
        self.assertEqual((own(r1, f"nvram_{n1:05d}"), own(r1, f"vlan.dat-{n1:05d}")), (b"R1 nvram", b"R1 vlans"))
        self.assertEqual((own(d1, f"c3725_i{nd}_nvram"), own(d1, f"c3725_i{nd}_rom")), (b"D1 nvram", b"D1 rom"))
        self.assertEqual(own(c1, "upper/etc/network/interfaces"), b"auto eth0\n")
        self.assertFalse(os.path.exists(os.path.join(lab, c1.get("id"), "upper/etc/network/.gns3_perms")))
        self.assertEqual(open(os.path.join(self.images, "iol/bin", IOL), "rb").read(), b"iol image")
        self.assertEqual(open(os.path.join(self.images, "dynamips", DYN), "rb").read(), b"dynamips image")
        # a saved NVRAM wins; without one, the startup config GNS3 kept is the lab's startup config of the device
        self.assertEqual((unl.startup_config(tree, int(r2.get("id"))), r2.get("config")), ("hostname R2\n", "1"))
        self.assertIsNone(unl.startup_config(tree, n1))
        self.assertIsNone(unl.startup_config(tree, nd))
        ifs = {(e.get("name"), i.get("id")): i for e in tree.getroot().iter("node") for i in e.iter("interface")}
        self.assertEqual({k: v.get(k) for v in [ifs["R1", "2"]] for k in ("type", "remote_id", "remote_if")},
                         {"type": "serial", "remote_id": fr.get("id"), "remote_if": "1"})
        self.assertEqual((ifs["FR", "1"].get("remote_id"), ifs["FR", "1"].get("remote_if")), (r1.get("id"), "2"))
        self.assertEqual((ifs["D1", "129"].get("type"), ifs["D1", "129"].get("name"), ifs["FR", "2"].get("remote_if")), ("serial", "s0/1", "129"))
        self.assertEqual(ifs["R1", "16"].get("network_id"), ifs["C1", "1"].get("network_id"))     # e0/1 - eth1
        self.assertEqual(ifs["D1", "16"].get("network_id"), ifs["R2", "0"].get("network_id"))     # fa1/0 - e0/0
        self.assertEqual(self.store.pulled, ["alpine:3.20"])
        notes = "\n".join(p.notes)
        for said in ("D2: not brought: it is a Dynamips c2691", "WIC-1ENET in WIC bay 1", "environment variables", "IOL licence file",
                     "R2: it ran on its image's own memory sizes"):
            self.assertIn(said, notes)

    def test_an_image_of_the_same_name_that_differs_is_kept_and_the_new_one_renamed(self):
        put(os.path.join(self.images, "iol/bin", IOL), b"someone else's image")
        put(os.path.join(self.images, "dynamips", DYN), b"dynamips image")          # the same one: shared
        p = self.project()
        path = self.bring(p)
        el = {e.get("name"): e for e in labstore.tree(path).getroot().iter("node")}
        self.assertEqual((el["R1"].get("image"), el["D1"].get("image")), ("i86bi-linux-l3-2.bin", DYN))
        self.assertEqual(open(os.path.join(self.images, "iol/bin", IOL), "rb").read(), b"someone else's image")
        self.assertEqual(sorted(os.listdir(os.path.join(self.images, "dynamips"))), [DYN])

    def test_a_wrong_checksum_or_a_failed_run_leaves_nothing(self):
        self.topo["topology"]["nodes"][0]["properties"]["md5sum"] = "0" * 32
        self.save()
        with self.assertRaises(gns3lab.Refused):
            self.bring(self.project())
        self.topo["topology"]["nodes"][0]["properties"]["md5sum"] = ""
        self.save()
        with patch("onewriter.publish", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.bring(self.project())
        left = [os.path.join(d, f) for d, _, fs in os.walk(self.images) for f in fs] + os.listdir(self.agent) + os.listdir(self.labs)
        self.assertEqual(left, [])

    def test_a_registry_that_is_down_is_named_and_the_lab_still_comes(self):
        self.store = Store(fail=True)
        p = self.project()
        self.assertTrue(self.bring(p))
        self.assertIn("alpine:3.20 could not be fetched", "\n".join(p.notes))
        self.store = Store(have=["alpine:3.20"])
        self.bring(self.project())
        self.assertEqual(self.store.pulled, [])                   # already in twinax's store


    def test_a_stopped_fetch_never_undoes_the_lab(self):
        class Stopping(Store):
            def pull(self, image, say):
                raise gns3lab.Refused("it was stopped")
        self.store = Stopping()
        p = self.project()
        path = p.bring(self.images, self.agent, self.labs, say=lambda *_: None, held=lambda files: {})
        with self.assertRaisesRegex(gns3lab.Refused, "stopped"):
            p.fetch_images(lambda *_: None)
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(os.path.isdir(os.path.join(self.agent, p.root.get("id"))))
        class Broken(Store):                                         # a registry answer the client does not expect
            def pull(self, image, say):
                raise KeyError("digest")
        self.store = Broken()
        p = self.project()
        path = self.bring(p)
        self.assertTrue(os.path.isfile(path))
        self.assertIn("alpine:3.20 could not be fetched", "\n".join(p.notes))
        self.store = Store(have=["not a name!"])                  # one unreadable name in the store: the others still count
        p = self.project()
        self.bring(p)
        self.assertEqual(self.store.pulled, ["alpine:3.20"])

    def test_an_iol_on_its_images_own_sizes_keeps_the_nvram_size_it_saved(self):
        self.topo["topology"]["nodes"][0]["properties"]["use_default_iou_values"] = True
        self.save()
        put(f"{self.proj}/project-files/iou/{R1}/nvram_00007", b"\0" * (64 << 10))
        a = {x["name"]: x for x, _, _, _ in self.project().nodes.values()}
        self.assertEqual((a["R1"]["ram"], a["R1"]["nvram"]), (256, 64))
        self.assertEqual((a["R2"]["ram"], a["R2"]["nvram"]), (256, 16))   # no saved NVRAM: IOL's own default

    def test_a_c7200_keeps_its_npe_midplane_and_base_address(self):
        self.topo["topology"]["nodes"].append(node(D2.replace("4", "9"), "dynamips", "D7", platform="c7200", image=DYN, dynamips_id=9,
                                                   npe="npe-g2", midplane="std", mac_addr="ca09.1A2b.0000"))
        self.topo["topology"]["nodes"].append(node(D2.replace("4", "8"), "dynamips", "D8", platform="c7200", image=DYN, dynamips_id=8, npe="npe-400"))
        self.save()
        tpl = {"c7200": {"dynamips_options": "-P 7200 -t npe-400 -o 4 -c 0x2102 -X"}}
        p = gns3lab.Project(self.proj, template=tpl.get, run=lambda cmd: (0, ""), store=self.store)
        p.build()
        a = {x["name"]: x for x, _, _, _ in p.nodes.values()}
        self.assertEqual(a["D7"]["dynamips_options"], "-P 7200 -t npe-g2 -o 4 -c 0x2102 -X -M std")
        self.assertEqual(a["D7"]["firstmac"], "ca:09:1a:2b:00:00")
        self.assertNotIn("dynamips_options", a["D8"])             # twinax's own c7200: nothing to say
        p = gns3lab.Project(self.proj, template={}.get, run=lambda cmd: (0, ""), store=self.store)
        p.build()
        self.assertIn("D7: its npe-g2 NPE and std midplane were not brought", "\n".join(p.notes))

    def test_a_serial_cable_the_start_path_refuses_is_named_not_brought(self):
        atm = D2.replace("4", "6")
        self.topo["topology"]["nodes"].append(node(atm, "atm_switch", "ATM", mappings={"0:1:100": "1:1:100"}))
        self.topo["topology"]["links"] += [link(R1, 2, 1, atm, 0, 0), link(D1, 0, 16, atm, 0, 1)]
        self.save()
        p = self.project()
        ser = [(e.get("name"), i.get("id")) for e in p.root.iter("node") for i in e.iter("interface") if i.get("type") == "serial"]
        self.assertFalse([x for x in ser if x[0] == "ATM"])
        notes = "\n".join(p.notes)
        self.assertIn("the cable R1 - ATM was not brought: R1's port cannot be cabled to ATM (atmswitch)", notes)
        self.assertIn("the cable D1 - ATM was not brought: it joins a serial port to an ATM port", notes)


class Archive(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.into = os.path.join(self.t, "stage")
        os.makedirs(self.into)
        self.zip = os.path.join(self.t, "p.gns3project")
        raw, base = os.path.join(self.t, "raw"), os.path.join(self.t, "router.qcow2")
        with open(raw, "wb") as f:
            f.truncate(1 << 20)
        qcow2.create_overlay(base, raw, "raw", 1 << 20)
        disk = os.path.join(self.t, "hda_disk.qcow2")
        qcow2.create_overlay(disk, "/home/someone/GNS3/images/QEMU/router.qcow2", "qcow2", 1 << 20)   # GNS3's own machine's path
        topo = {"type": "topology", "name": "z", "topology": {"nodes": [node(Q1, "qemu", "Q", hda_disk_image="router.qcow2")], "links": []}}
        self.members = [("project.gns3", json.dumps(topo).encode()), (f"project-files/qemu/{Q1}/hda_disk.qcow2", open(disk, "rb").read()),
                        ("images/qemu/router.qcow2", open(base, "rb").read())]     # a remote server's image: lower case
        self.ran = []

    def make(self, members=None, link=None, method=zipfile.ZIP_DEFLATED):
        with zipfile.ZipFile(self.zip, "w", method) as z:
            for name, data in members or self.members:
                z.writestr(name, data)
            if link:
                i = zipfile.ZipInfo(link)
                i.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(i, "/etc/shadow")

    def tool(self, cmd):
        self.ran.append(cmd)
        if cmd[1] == "info":
            return 0, json.dumps({"format": "qcow2"})
        return 0, ""

    def unpack(self):
        with patch.object(gns3lab.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=100 << 30)):
            return gns3lab.unpack(self.zip, self.into, run=self.tool, say=lambda *_: None)

    def test_a_portable_project_unpacks_and_its_disk_is_pointed_at_its_image(self):
        self.make()
        project, pics = self.unpack()
        self.assertEqual(pics, os.path.join(self.into, "images/QEMU"))
        self.assertTrue(os.path.isfile(os.path.join(pics, "router.qcow2")))
        self.assertTrue(os.path.isfile(os.path.join(project, "project.gns3")))
        rebase = [c for c in self.ran if c[1] == "rebase"]
        self.assertEqual(len(rebase), 1)
        self.assertEqual((rebase[0][rebase[0].index("-b") + 1], rebase[0][-1]),
                         (os.path.join(pics, "router.qcow2"), os.path.join(project, f"project-files/qemu/{Q1}/hda_disk.qcow2")))
        self.assertEqual(sorted(os.listdir(os.path.join(self.into, "images"))), ["IOS", "IOU", "QEMU"])

    def test_hostile_archives_write_nothing(self):
        cases = {"outside": dict(members=self.members + [("../evil", b"x")]),
                 "absolute": dict(members=self.members + [("/etc/evil", b"x")]),
                 "a link": dict(link="project-files/x"),
                 "twice": dict(members=self.members + [("images/QEMU/router.qcow2", b"x")]),
                 "no project": dict(members=self.members[1:]),
                 "image elsewhere": dict(members=self.members + [("images/QEMU/sub/x.qcow2", b"x")])}
        for what, kw in cases.items():
            with self.subTest(what), patch("warnings.warn"):
                self.make(**kw)
                with self.assertRaises(gns3lab.Refused):
                    self.unpack()
                self.assertEqual(os.listdir(self.into), [])
                self.assertFalse(os.path.exists(os.path.join(self.t, "evil")))

    def test_each_file_keeps_its_own_mode(self):
        members = list(self.members)
        with zipfile.ZipFile(self.zip, "w") as z:
            for name, data in members:
                z.writestr(name, data)
            for name, mode in (("project-files/docker/x/run.sh", 0o755), ("project-files/docker/x/conf", 0o644)):
                i = zipfile.ZipInfo(name)
                i.external_attr = (stat.S_IFREG | mode) << 16
                z.writestr(i, b"data")
        project, _ = self.unpack()
        mode = lambda f: stat.S_IMODE(os.stat(os.path.join(project, "project-files/docker/x", f)).st_mode)
        self.assertEqual((mode("run.sh"), mode("conf")), (0o755, 0o644))

    def test_a_damaged_archive_is_refused_in_a_sentence(self):
        self.make(method=zipfile.ZIP_STORED)                        # a byte changed inside a stored member: its CRC no longer matches
        data = bytearray(open(self.zip, "rb").read())
        at = data.find(b"QFI\xfb")
        data[at + 200] ^= 0xFF
        open(self.zip, "wb").write(bytes(data))
        with self.assertRaisesRegex(gns3lab.Refused, "is damaged"):
            self.unpack()

    def test_a_disk_whose_data_is_in_another_file_is_never_opened(self):
        for i in (1, 2):                                            # the device's own disk, then the image it lies on
            with self.subTest(member=self.members[i][0]):
                data = bytearray(self.members[i][1])
                data[72:80] = (4).to_bytes(8, "big")                # incompatible bit 2: an external data file
                members = list(self.members)
                members[i] = (members[i][0], bytes(data))
                shutil.rmtree(self.into)
                os.makedirs(self.into)
                self.ran = []
                self.make(members=members)
                with self.assertRaisesRegex(gns3lab.Refused, "another file"):
                    self.unpack()
                self.assertEqual(self.ran, [])                      # qemu-img never opened either

    def test_too_big_or_unreadable_compression_is_refused_by_name(self):
        self.make()
        with patch.object(gns3lab.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=1 << 20)), \
                self.assertRaisesRegex(gns3lab.Refused, "not enough free space"):
            gns3lab.unpack(self.zip, self.into, run=self.tool, say=lambda *_: None)
        self.make(method=zipfile.ZIP_LZMA)
        with patch.object(gns3lab, "ZIP_KINDS", {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}), \
                self.assertRaisesRegex(gns3lab.Refused, "compression \"none\""):
            self.unpack()
        self.assertEqual(os.listdir(self.into), [])


class Http:
    """A GNS3 server as urllib sees it: (method, path) -> (status, body); `need` is the Authorization it asks for."""
    def __init__(self, routes, need=None):
        self.routes, self.need, self.asked = routes, need, []

    def __call__(self, req, timeout):
        path = req.full_url.split("3080", 1)[1]
        self.asked.append((req.get_method(), path, req.headers.get("Authorization"), req.data))
        key = (req.get_method(), path.split("?")[0])
        if key not in self.routes:
            raise urllib.error.HTTPError(req.full_url, 404, "no", {}, io.BytesIO(b'{"message": "not found"}'))
        if self.need and not key[1].endswith("/version") and "authenticate" not in key[1] and req.headers.get("Authorization") != self.need:
            raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b'{"message": "sign in"}'))
        status, body = self.routes[key]
        if status != 200:
            raise urllib.error.HTTPError(req.full_url, status, "no", {}, io.BytesIO(json.dumps(body).encode()))
        return io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())


class Server(unittest.TestCase):
    PW = "s3cret-Pass"

    def v3(self):
        return Http({("GET", "/v3/version"): (200, {"version": "3.0.4"}),
                     ("POST", "/v3/access/users/authenticate"): (200, {"access_token": "TOKEN"}),
                     ("GET", "/v3/projects"): (200, [{"name": "lab", "project_id": "P1", "status": "closed"}]),
                     ("GET", "/v3/projects/P1/export"): (200, b"PK-archive-bytes")}, need="Bearer TOKEN")

    def test_a_3x_server_signs_in_lists_and_exports_with_every_image(self):
        http = self.v3()
        s = gns3lab.Server("http://gns3:3080/some/path", "admin", self.PW, opener=http)
        self.assertEqual((s.api, s.version), ("v3", "3.0.4"))
        self.assertEqual(s.projects(), [{"name": "lab", "id": "P1", "status": "closed"}])
        dest = os.path.join(tempfile.mkdtemp(), "x.zip")
        self.addCleanup(shutil.rmtree, os.path.dirname(dest))
        s.export(s.pick("lab")["id"], dest, say=lambda *_: None, room=lambda p: types.SimpleNamespace(free=100 << 30))
        self.assertEqual(open(dest, "rb").read(), b"PK-archive-bytes")
        q = http.asked[-1][1]
        for want in ("include_images=true", "compression=none", "include_snapshots=false"):
            self.assertIn(want, q)
        self.assertEqual(json.loads(http.asked[1][3]), {"username": "admin", "password": self.PW})

    def test_a_22_server_with_basic_sign_in_and_a_running_project(self):
        import base64
        basic = "Basic " + base64.b64encode(f"admin:{self.PW}".encode()).decode()
        http = Http({("GET", "/v2/version"): (200, {"version": "2.2.61"}),
                     ("GET", "/v2/projects"): (200, [{"name": "lab", "project_id": "P1", "status": "opened"},
                                                     {"name": "dup", "project_id": "A"}, {"name": "dup", "project_id": "B"}]),
                     ("GET", "/v2/projects/P1/nodes"): (200, [{"name": "R1", "status": "started"}, {"name": "R2", "status": "stopped"},
                                                               {"name": "SW", "status": "started", "node_type": "ethernet_switch"}]),
                     ("GET", "/v2/projects/A/export"): (500, {"message": "Traceback ... 'dict' object has no attribute 'id'"})}, need=basic)
        s = gns3lab.Server("http://gns3:3080", "admin", self.PW, opener=http)
        self.assertEqual(s.api, "v2")
        with self.assertRaisesRegex(gns3lab.Refused, "^R1 is running in GNS3"):    # GNS3's own switch is always "started": not named
            s.pick("lab")
        http.routes[("GET", "/v2/projects/P1/nodes")] = (200, [{"name": "SW", "status": "started", "node_type": "ethernet_switch"},
                                                              {"name": "FR", "status": "started", "node_type": "frame_relay_switch"}])
        self.assertEqual(s.pick("lab")["id"], "P1")
        dest = os.path.join(tempfile.mkdtemp(), "x.zip")
        self.addCleanup(shutil.rmtree, os.path.dirname(dest))
        with self.assertRaisesRegex(gns3lab.Refused, "open the project in GNS3"):     # GNS3 2.2's own fault on a closed project
            s.export("A", dest, say=lambda *_: None, room=lambda p: types.SimpleNamespace(free=100 << 30), closed=True)
        with self.assertRaisesRegex(gns3lab.Refused, "give its id"):
            s.pick("dup")
        self.assertEqual(s.pick("A")["name"], "dup")

    def test_a_refused_sign_in_says_so_and_never_shows_the_password(self):
        http = self.v3()
        http.routes[("POST", "/v3/access/users/authenticate")] = (401, {"message": "bad"})
        with self.assertRaises(gns3lab.Refused) as e:
            gns3lab.Server("http://gns3:3080", "admin", self.PW, opener=http)
        self.assertEqual("The GNS3 server refused the user name or password.", str(e.exception))
        with self.assertRaisesRegex(gns3lab.Refused, "address is http"):
            gns3lab.Server("file:///etc/passwd", opener=http)

    def test_no_answer_is_one_sentence_that_names_the_address_and_asks_once(self):
        import socket, urllib.error
        for why, said in ((ConnectionRefusedError(111, "Connection refused"), "Nothing answers at gns3:3080. Check that the GNS3 server is running and listens on that port."),
                          (socket.gaierror(-2, "Name or service not known"), "No machine is called gns3."),
                          (TimeoutError("timed out"), "gns3:3080 did not answer in 10 s. Check the address."),
                          (OSError(113, "No route to host"), "No GNS3 server answered at gns3:3080. Check the address.")):
            asked = []
            def http(req, timeout, why=why):
                asked.append(req.full_url)
                raise urllib.error.URLError(why)
            with self.assertRaises(gns3lab.Refused) as e:
                gns3lab.Server("http://gns3:3080", opener=http)
            self.assertEqual(str(e.exception), said)
            self.assertEqual(len(asked), 1)

    def test_a_server_before_22_is_said_too_old(self):
        with self.assertRaisesRegex(gns3lab.Refused, "too old .2.1.21.: 2.2 or newer"):
            gns3lab.Server("http://gns3:3080", opener=Http({("GET", "/v2/version"): (200, {"version": "2.1.21"})}))

    def test_a_password_in_the_address_is_refused_without_showing_it(self):
        with self.assertRaises(gns3lab.Refused) as e:
            gns3lab.Server(f"http://admin:{self.PW}@gns3:3080", opener=self.v3())
        self.assertNotIn(self.PW, str(e.exception))
        self.assertIn("--user", str(e.exception))
        s = gns3lab.Server("http://gns3:3080/x?y#z", opener=self.v3())
        self.assertEqual(s.base, "http://gns3:3080")

    def test_a_redirect_is_never_followed_with_the_sign_in(self):
        import http.server, threading
        asked = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append((self.path, self.headers.get("Authorization")))
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with self.assertRaises(gns3lab.Refused):
            gns3lab.Server(f"http://127.0.0.1:{srv.server_port}", "admin", self.PW)
        self.assertEqual([p for p, _ in asked], ["/v3/version", "/v2/version"])     # never /elsewhere

    def test_an_export_stops_when_the_disk_fills(self):
        http = self.v3()
        http.routes[("GET", "/v3/projects/P1/export")] = (200, b"x" * (600 << 20))
        s = gns3lab.Server("http://gns3:3080", "admin", self.PW, opener=http)
        free = iter([20 << 30, 20 << 30, 5 << 30])                  # the room shrinks while it comes
        dest = os.path.join(tempfile.mkdtemp(), "x.zip")
        self.addCleanup(shutil.rmtree, os.path.dirname(dest))
        with self.assertRaisesRegex(gns3lab.Refused, "10 GB stay free"):
            s.export("P1", dest, say=lambda *_: None, room=lambda p: types.SimpleNamespace(free=next(free)))
        self.assertLess(os.path.getsize(dest), 600 << 20)

    def test_the_password_comes_from_the_environment_or_stdin_never_argv(self):
        self.assertEqual(gns3lab.password({"GNS3_PASSWORD": "a"}, io.StringIO("b\n")), "a")
        self.assertEqual(gns3lab.password({}, io.StringIO("b\nc\n")), "b")


class Staging(unittest.TestCase):
    def test_a_staging_folder_in_use_is_never_swept(self):
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        held, lock = gns3lab.stage(t)
        gone, lock2 = gns3lab.stage(t)
        lock2.close()                                               # its run ended (or was cut) without taking it away
        os.mkdir(os.path.join(t, gns3lab.STAGE + "young"))          # a run between its mkdir and its lock
        mine, lock3 = gns3lab.stage(t)
        self.assertTrue(os.path.isdir(gone))                        # free, but made this minute: maybe not locked yet
        lock3.close()
        mine, lock3 = gns3lab.stage(t, now=lambda: time.time() + 120)
        self.assertTrue(os.path.isdir(held))
        self.assertFalse(os.path.exists(gone))
        self.assertTrue(os.path.isdir(os.path.join(t, gns3lab.STAGE + "young")))
        lock.close(); lock3.close()


if __name__ == "__main__":
    unittest.main()

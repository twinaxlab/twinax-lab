"""Image sources (release order G step 4): reading twinax lists, appliance files and archives of them, getting an entry
(downloaded into an upload and finished as one, checked by size and md5), the catalogue rows, the routes."""
import gzip, hashlib, importlib.util, io, json, os, sys, tarfile, tempfile, types, unittest, zipfile
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, ROOT)


class Fail(Exception):
    def __init__(self, code=500, msg=""):
        super().__init__(msg)
        self.code, self.msg = code, msg


def load():
    """store and imagesources on a core of this test's own (both read `core` at import and at call)."""
    fake = types.ModuleType("core")
    fake.EXTRA_ROUTES, fake.Fail, fake.jobs, fake.ADDONS = {}, Fail, {}, "/nowhere"
    fake.need_admin = lambda u: None
    fake.image_free = lambda name: None
    fake.__getattr__ = lambda name: mock.MagicMock()
    mods = {}
    with mock.patch.dict(sys.modules, {"core": fake}):
        for name in ("store", "imagesources"):
            spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, name + ".py"))
            m = importlib.util.module_from_spec(spec)
            sys.modules[name] = m
            spec.loader.exec_module(m)
            mods[name] = m
    return mods["store"], mods["imagesources"], fake


MD5 = hashlib.md5(b"abc").hexdigest()
APPLIANCE_V4 = {"name": "Acme Router", "registry_version": 4, "vendor_name": "Acme", "vendor_url": "https://acme.example/",
                "description": "A router.", "port_name_format": "Gi0/{port1}", "first_port_name": "Mgmt0",
                "qemu": {"adapter_type": "e1000", "adapters": 4, "ram": 1024, "cpus": 2, "console_type": "telnet", "arch": "x86_64",
                         "hda_disk_interface": "virtio", "options": "-cpu host", "kvm": "require"},
                "images": [{"filename": "acme-1.0.qcow2", "version": "1.0", "md5sum": MD5, "filesize": 3,
                            "download_url": "https://acme.example/dl", "direct_download_url": "https://acme.example/acme-1.0.qcow2"},
                           {"filename": "acme-2.0.qcow2", "version": "2.0", "md5sum": MD5, "filesize": 3, "download_url": "https://acme.example/dl"}],
                "versions": [{"name": "1.0 (x86_64)", "images": {"hda_disk_image": "acme-1.0.qcow2"}},
                             {"name": "2.0", "images": {"hda_disk_image": "acme-2.0.qcow2"}},
                             {"name": "3.0", "images": {"hda_disk_image": "missing.qcow2"}}]}
APPLIANCE_V8 = {"name": "Cloud Guest", "registry_version": 8, "vendor_name": "Distro",
                "settings": [{"name": "default", "default": True, "template_type": "qemu",
                              "template_properties": {"platform": "x86_64", "adapters": 1, "ram": 1536, "console_type": "vnc"}},
                             {"name": "arm", "template_type": "qemu", "template_properties": {"platform": "aarch64"}}],
                "images": [{"filename": "g.qcow2", "version": "1", "md5sum": MD5, "filesize": 3, "direct_download_url": "https://d.example/g.qcow2"},
                           {"filename": "g-arm.qcow2", "version": "1", "md5sum": MD5, "filesize": 3, "direct_download_url": "https://d.example/a.qcow2"},
                           {"filename": "seed.iso", "version": "1", "md5sum": MD5, "filesize": 3, "direct_download_url": "https://d.example/seed.iso"}],
                "versions": [{"name": "1 (x86_64)", "images": {"hda_disk_image": "g.qcow2", "cdrom_image": "seed.iso"}},
                             {"name": "1 (aarch64)", "settings": "arm", "images": {"hda_disk_image": "g-arm.qcow2"}}]}
DOCKER = {"name": "Tool Box", "registry_version": 4, "vendor_name": "Tools", "docker": {"adapters": 1, "image": "ghcr.io/tools/box:2"}}


class Response(io.BytesIO):
    def __init__(self, data, length=True):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))} if length else {}


def opener_of(table, seen=None):
    def open_(req, timeout=None):
        url = req.full_url
        (seen if seen is not None else []).append(url)
        if url not in table:
            raise OSError("no route to host")
        return Response(table[url])
    return open_


def zipped(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return b.getvalue()


class Reading(unittest.TestCase):
    def setUp(self):
        self.store, self.src, self.core = load()

    def test_the_built_in_list_is_whole(self):
        own = self.src._own_list()
        self.assertEqual(len(own), len(json.load(open(self.src.BUILT_IN))["images"]))     # no entry dropped as unreadable
        how = {e["template"] + "-" + e["version"]: e["how"] for e in own}
        self.assertEqual(how["mikrotik-7.25.3"], "direct")
        self.assertEqual(how["vios-15.9.3M6"], "vendor")
        for e in own:
            self.assertTrue(e["vendor_url"].startswith("https://"), e)

    def test_an_appliance_becomes_entries_and_a_template(self):
        entries = self.src.appliance_entries(APPLIANCE_V4)
        self.assertEqual([(e["version"], e["how"]) for e in entries], [("1.0", "direct"), ("2.0", "vendor")])   # 3.0: no such file
        self.assertEqual(entries[0]["files"][0]["dest"], "virtioa.qcow2")
        t = entries[0]["settings"]
        self.assertEqual((t["type"], t["cpu"], t["ram"], t["ethernet"], t["qemu_nic"], t["eth_format"]), ("qemu", 2, 1024, 4, "e1000", "Gi0/{1}"))
        self.assertEqual(t["eth_name"], ["Mgmt0", "Gi0/1", "Gi0/2", "Gi0/3"])
        self.assertTrue(t["qemu_options"].endswith("-cpu host") and "-serial mon:stdio" in t["qemu_options"])
        self.store.check_template(dict(t))                       # what Import a device type accepts
        self.assertEqual(entries[0]["template"], "acmerouter")

    def test_the_newer_format_inherits_its_default_and_leaves_other_processors_out(self):
        entries = self.src.appliance_entries(APPLIANCE_V8)
        self.assertEqual([e["version"] for e in entries], ["1"])
        self.assertEqual(sorted(f["dest"] for f in entries[0]["files"]), ["cdrom.iso", "hda.qcow2"])
        self.assertEqual((entries[0]["settings"]["console"], entries[0]["settings"]["ram"]), ("vnc", 1536))

    def test_a_container_appliance_names_its_image(self):
        e, = self.src.appliance_entries(DOCKER)
        self.assertEqual((e["type"], e["image"], e["how"], e["version"]), ("docker", "ghcr.io/tools/box:2", "docker", "2"))
        self.assertEqual(self.src.image_name(e), "ghcr.io/tools/box:2")

    def test_an_archive_is_read_file_by_file(self):
        data = zipped({"repo/appliances/a.gns3a": json.dumps(APPLIANCE_V4), "repo/appliances/b.gns3a": json.dumps(DOCKER),
                       "repo/appliances/bad.gns3a": "{not json", "repo/package.json": '{"name": "x"}', "repo/README.md": "#"})
        entries, problems = self.src.parse(data)
        self.assertEqual(len(entries), 3)
        self.assertEqual(problems, ["bad.gns3a: it is not a list of images twinax reads (not JSON)"])
        t = io.BytesIO()
        with tarfile.open(fileobj=t, mode="w:gz") as tf:
            raw = json.dumps(APPLIANCE_V8).encode()
            info = tarfile.TarInfo("x/c.gns3a"); info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
        self.assertEqual(len(self.src.parse(t.getvalue())[0]), 1)
        with self.assertRaisesRegex(self.src.SourceError, "holds no list"):
            self.src.parse(zipped({"a.txt": "x"}))

    def test_a_file_of_another_shape_is_one_problem_and_a_page_must_be_a_web_address(self):
        hostile = dict(APPLIANCE_V8, settings=[{"name": ["x"], "default": True, "template_properties": []}])
        entries, problems = self.src.parse(zipped({"h.gns3a": json.dumps(hostile), "d.gns3a": json.dumps(DOCKER)}))
        self.assertEqual((len(entries), len(problems)), (1, 1))
        self.assertIn("h.gns3a: it is not a list of images twinax reads", problems[0])
        e, = self.src.appliance_entries(dict(DOCKER, vendor_url="javascript:alert(1)", name=["a"]))
        self.assertEqual((e["vendor_url"], e["product"]), (None, "['a']"))

    def test_a_damaged_member_or_a_cut_download_is_a_sentence_never_a_crash(self):
        data = bytearray(zipped({"a.gns3a": json.dumps(APPLIANCE_V4), "b.gns3a": json.dumps(DOCKER)}))
        i = data.find(b"registry_version")                        # a's stored bytes changed: its CRC no longer matches
        data[i] ^= 1
        entries, problems = self.src.parse(bytes(data))
        self.assertEqual(([e["type"] for e in entries], len(problems)), (["docker"], 1))
        self.assertIn("a.gns3a: it could not be unpacked (BadZipFile)", problems[0])
        with self.assertRaisesRegex(self.src.SourceError, "damaged"):
            self.src.parse(gzip.compress(b"x" * 4000)[:60])
        def cut(req, timeout=None):              # the module's own http.client: load() reimports what it first imported
            raise self.src.http.client.IncompleteRead(b"PK")
        with self.assertRaisesRegex(self.src.SourceError, "could not be read"):
            self.src._fetch("https://lists.example/l.zip", 100, cut)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(self.src, "parse", side_effect=RuntimeError("encrypted")):
            self.core.DATA = d
            doc = self.src.read("https://lists.example/l.zip", opener_of({"https://lists.example/l.zip": b"x"}))
            self.assertEqual((doc["error"], doc["entries"], bool(doc["tried"])), ("it could not be read (RuntimeError)", [], True))

    def test_an_untagged_container_is_the_latest_one(self):
        e, = self.src.appliance_entries(dict(DOCKER, docker={"adapters": 1, "image": "gns3/box"}))
        self.assertEqual((e["image"], e["version"]), ("gns3/box:latest", "latest"))
        e = self.src._own({"template": "box", "version": "1", "type": "docker", "image": "localhost:5000/box"})
        self.assertEqual(e["image"], "localhost:5000/box:latest")

    def test_a_member_larger_than_its_cap_is_one_problem(self):
        with mock.patch.object(self.src, "MEMBER_MAX", 100):
            entries, problems = self.src.parse(zipped({"big.gns3a": json.dumps(APPLIANCE_V4), "d.gns3a": json.dumps(DOCKER)}))
        self.assertEqual((len(entries), problems), (0, ["big.gns3a: larger than 1 MB", "d.gns3a: larger than 1 MB"]))

    def test_a_repository_page_is_read_as_its_archive(self):
        seen = []
        data = zipped({"r/a.gns3a": json.dumps(DOCKER)})
        self.src._fetch("https://github.com/acme/registry", 1 << 20, opener_of({"https://github.com/acme/registry/archive/HEAD.zip": data}, seen))
        self.assertEqual(seen, ["https://github.com/acme/registry/archive/HEAD.zip"])
        with self.assertRaises(self.src.SourceError):
            self.src._fetch("file:///etc/passwd", 100)

    def test_a_source_that_fails_keeps_its_last_good_list(self):
        with tempfile.TemporaryDirectory() as d:
            self.core.DATA = d
            url = "https://lists.example/images.json"
            good = json.dumps({"format": "twinax-images/1", "images": [{"template": "linux", "type": "qemu", "version": "1",
                                                                         "file": "a.qcow2", "md5": MD5, "size": 3}]}).encode()
            self.assertEqual(len(self.src.read(url, opener_of({url: good}))["entries"]), 1)
            doc = self.src.read(url, opener_of({}))
            self.assertEqual((len(doc["entries"]), doc["error"]), (1, "it could not be read: no route to host"))
            self.src._save_list([{"url": url}])
            with mock.patch.object(self.src, "_read_later") as later:
                got = self.src.all_entries()
            later.assert_not_called()                             # tried a moment ago: not read again
            self.assertIn((self.src.sid(url), doc["entries"][0]), got)
            # a hand-damaged kept list loses only its wrong entries, never the page that reads it
            path = self.src._cache_path(self.src.sid(url))
            json.dump({"entries": [{"type": "qemu"}, "x", doc["entries"][0]], "at": int(__import__("time").time())}, open(path, "w"))
            with mock.patch.object(self.src, "_read_later"):
                self.assertEqual([e for s, e in self.src.all_entries() if s != "twinax"], [doc["entries"][0]])
            json.dump({"entries": {"a": 1}}, open(path, "w"))
            with mock.patch.object(self.src, "_read_later"):
                self.assertEqual([e for s, e in self.src.all_entries() if s != "twinax"], [])


class Getting(unittest.TestCase):
    def setUp(self):
        self.store, self.src, self.core = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store.UPLOAD_ROOT = os.path.join(self.tmp.name, "up")
        # imagepaths is the real module, shared with every other test: put back what was there (not what this set)
        self.addCleanup(setattr, self.store.imagepaths, "IMAGES_ROOT", self.store.imagepaths.IMAGES_ROOT)
        self.store.imagepaths.IMAGES_ROOT = os.path.join(self.tmp.name, "images")
        os.makedirs(self.store.UPLOAD_ROOT)
        self.store.templates = lambda: {"linux": {}}

    def file(self, **kw):
        return {"file": "r1.bin", "md5": MD5, "size": 3, "url": "https://x.example/r1", "compression": None, **kw}

    def test_a_download_is_checked_and_unpacked(self):
        part = os.path.join(self.tmp.name, "p")
        lines = []
        self.src.download(self.file(), part, lines.append, opener_of({"https://x.example/r1": b"abc"}))
        self.assertEqual((open(part, "rb").read(), lines), (b"abc", ["r1.bin: 99%"]))       # 100 % is the job's end
        for packed, data in (("zip", zipped({"r1.bin": b"abc"})), ("gzip", gzip.compress(b"abc"))):
            self.src.download(self.file(compression=packed), part, lines.append, opener_of({"https://x.example/r1": data}))
            self.assertEqual(open(part, "rb").read(), b"abc")
            self.assertFalse(os.path.exists(part + ".packed"))
        with self.assertRaisesRegex(self.src.SourceError, "checksum"):
            self.src.download(self.file(), part, lines.append, opener_of({"https://x.example/r1": b"abd"}))
        with self.assertRaisesRegex(self.src.SourceError, "size"):
            self.src.download(self.file(), part, lines.append, opener_of({"https://x.example/r1": b"abcd"}))
        with self.assertRaisesRegex(self.src.SourceError, "cannot unpack"):
            self.src.download(self.file(compression="7z"), part, lines.append, opener_of({"https://x.example/r1": b"abc"}))

    def spec(self, **kw):
        return json.dumps({"kind": "iol", "template": "iol", "name": "r1", "files": [self.file(**kw)]})

    def test_fetch_installs_through_the_upload_and_leaves_nothing_on_failure(self):
        with mock.patch.dict(sys.modules, {"store": self.store, "core": self.core}):
            self.src.fetch(self.spec(), opener_of({"https://x.example/r1": b"abc"}))
            image = os.path.join(self.store.imagepaths.IMAGES_ROOT, "iol", "bin", "r1.bin")
            self.assertEqual(open(image, "rb").read(), b"abc")
            self.assertEqual(os.listdir(self.store.UPLOAD_ROOT), [])
            os.remove(image)
            with self.assertRaises(self.src.SourceError):
                self.src.fetch(self.spec(), opener_of({"https://x.example/r1": b"abd"}))
            self.assertFalse(os.path.exists(image))
            self.assertEqual(os.listdir(self.store.UPLOAD_ROOT), [])

    def test_a_packed_download_cut_by_a_restart_is_swept_and_removed_with_its_upload(self):
        uid = self.store.create_upload({"kind": "iol", "name": "r", "files": [{"filename": "r.bin", "size": 3}]})["id"]
        packed = self.store._part_path(uid, 0) + ".packed"
        open(packed, "wb").write(b"zz")
        self.store._remove_upload_files(uid, self.store._upload_meta(uid)[2])
        self.assertEqual(os.listdir(self.store.UPLOAD_ROOT), [])
        uid = self.store.create_upload({"kind": "iol", "name": "r", "files": [{"filename": "r.bin", "size": 3}]})["id"]
        open(self.store._part_path(uid, 0) + ".packed", "wb").write(b"zz")
        old = __import__("time").time() - 2 * self.store.SWEEP_S
        for n in os.listdir(self.store.UPLOAD_ROOT):
            os.utime(os.path.join(self.store.UPLOAD_ROOT, n), (old, old))
        self.core.jobs = {}
        self.assertEqual(self.store.sweep_uploads(), [uid])
        self.assertEqual(os.listdir(self.store.UPLOAD_ROOT), [])
        with mock.patch.object(self.store.shutil, "disk_usage", return_value=types.SimpleNamespace(free=500)):
            with self.assertRaisesRegex(Fail, "free disk space"):           # 300 + 300 packed beside it: 660 > 500
                self.store.create_upload({"kind": "iol", "name": "r", "files": [{"filename": "r.bin", "size": 300}], "packed": 300})
            self.store.create_upload({"kind": "iol", "name": "r", "files": [{"filename": "r.bin", "size": 300}], "packed": "x"})

    def test_an_upload_is_checked_against_its_md5(self):
        uid = self.store.create_upload({"kind": "iol", "name": "r", "files": [{"filename": "r.bin", "size": 3, "md5": MD5.upper()}]})["id"]
        self.store.write_upload_chunk(uid, 0, b"abc")
        self.store._verify_upload(uid, self.store._upload_meta(uid)[2])
        uid = self.store.create_upload({"kind": "iol", "name": "r2", "files": [{"filename": "r.bin", "size": 3, "md5": "0" * 32}]})["id"]
        self.store.write_upload_chunk(uid, 0, b"abc")
        with self.assertRaisesRegex(Fail, "md5"):
            self.store._verify_upload(uid, self.store._upload_meta(uid)[2])
        with self.assertRaises(Fail):
            self.store.create_upload({"kind": "iol", "name": "r3", "files": [{"filename": "r.bin", "size": 3, "md5": "zz"}]})


class Routes(unittest.TestCase):
    def setUp(self):
        self.store, self.src, self.core = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.core.DATA = self.tmp.name
        self.patch = mock.patch.dict(sys.modules, {"store": self.store, "core": self.core})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def ctx(self, **body):
        return types.SimpleNamespace(user={"role": "admin"}, body=body, q={})

    def test_add_and_remove_a_source(self):
        with self.assertRaisesRegex(Fail, "http or https"):
            self.src._route_add(self.ctx(url="ftp://x"))
        with mock.patch.object(self.src, "read", return_value={"entries": [], "error": "it could not be read: refused"}):
            with self.assertRaisesRegex(Fail, "refused"):
                self.src._route_add(self.ctx(url="https://a.example/l.json"))
        self.assertEqual(self.src.configured(), [])                # a source that gave nothing is not kept
        with mock.patch.object(self.src, "_fetch", side_effect=self.src.SourceError("it could not be read: refused")):
            with self.assertRaisesRegex(Fail, "refused"):
                self.src._route_add(self.ctx(url="https://c.example/l.json"))
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, "image-sources")), [])     # nor what its read wrote
        with mock.patch.object(self.src, "read", return_value={"entries": [{}], "error": None}):
            out = self.src._route_add(self.ctx(url="https://a.example/l.json"))
            with self.assertRaisesRegex(Fail, "already"):
                self.src._route_add(self.ctx(url="https://a.example/l.json"))
        self.assertEqual([r["id"] for r in out["sources"]][1:], [self.src.sid("https://a.example/l.json")])
        self.assertEqual(out["sources"][0]["id"], "twinax")
        self.src._route_remove(self.ctx(url="https://a.example/l.json"))
        self.assertEqual(self.src.configured(), [])
        # a read that ends after its source was removed leaves no kept list behind
        url = "https://b.example/l.json"
        with mock.patch.object(self.src, "_fetch", return_value=json.dumps({"format": "twinax-images/1", "images": []}).encode()), \
                mock.patch.object(self.src.threading, "Thread", lambda target, **k: types.SimpleNamespace(start=target)):
            self.src._read_later(url)
        self.assertFalse(os.path.exists(self.src._cache_path(self.src.sid(url))))

    def test_this_servers_index_is_a_fixed_row_where_it_has_one(self):
        self.store.index_row = lambda: {"id": "index", "fixed": True}
        self.assertEqual([r["id"] for r in self.src.rows()], ["twinax", "index"])
        self.store.index_row = lambda: None
        self.assertEqual([r["id"] for r in self.src.rows()], ["twinax"])

    def test_a_vendor_entry_says_where_and_what_and_a_direct_one_starts_a_job(self):
        e = self.src._own(json.load(open(self.src.BUILT_IN))["images"][2])
        with mock.patch.object(self.src, "all_entries", return_value=[("twinax", e)]):
            out = self.src._route_get(self.ctx(id=self.src.entry_id("twinax", e)))
            self.assertEqual((out["vendor"], out["name"], out["files"][0]["md5"]), (e["vendor_url"], "vios-15.9.3M6", e["files"][0]["md5"]))
            with self.assertRaisesRegex(Fail, "no longer"):
                self.src._route_get(self.ctx(id="twinax:qemu:gone-1"))
        d = dict(e, how="direct")
        started = []
        self.store.templates = lambda: {"vios": {}}
        self.core.subprocess = types.SimpleNamespace(STDOUT=-2, Popen=lambda cmd, **k: (started.append(cmd), types.SimpleNamespace(poll=lambda: None))[1])
        with mock.patch.object(self.src, "all_entries", return_value=[("twinax", d)]):
            out = self.src._route_get(self.ctx(id=self.src.entry_id("twinax", d)))
            self.assertEqual(out["name"], "vios-15.9.3M6")
            self.assertEqual(started[0][2:3], ["fetch"])
            self.assertEqual(json.loads(started[0][3])["name"], "15.9.3M6")             # the spec on its command line: no file left
            with self.assertRaisesRegex(Fail, "already downloading"):
                self.src._route_get(self.ctx(id=self.src.entry_id("twinax", d)))
        self.core.jobs = {}
        self.core.images_installed = lambda: [{"type": "qemu", "name": "vios-15.9.3M6", "mb": 55}]
        with mock.patch.object(self.src, "all_entries", return_value=[("twinax", d)]), self.assertRaisesRegex(Fail, "already installed"):
            self.src._route_get(self.ctx(id=self.src.entry_id("twinax", d)))
        self.core.images_installed = lambda: []
        self.store.templates = lambda: {"vios": {"type": "docker"}}
        with mock.patch.object(self.src, "all_entries", return_value=[("twinax", d)]), self.assertRaisesRegex(Fail, "another kind"):
            self.src._route_get(self.ctx(id=self.src.entry_id("twinax", d)))

    def test_an_appliance_file_becomes_a_device_type_with_its_versions(self):
        written = []
        self.store.templates = lambda: {}
        self.store.custom_list = lambda: []
        self.store._write_custom = lambda name, doc, new=False: written.append((name, doc, new))
        out = self.src._route_type(self.ctx(text=json.dumps(APPLIANCE_V4)))
        self.assertEqual((out["name"], out["added"], [v["how"] for v in out["versions"]]), ("acmerouter", True, ["direct", "vendor"]))
        name, doc, new = written[0]
        self.assertEqual((name, doc["kind"], doc["defaults"]["ram"], new), ("acmerouter", "qemu", 1024, True))
        # its versions stay gettable from Images: kept as a source of its own
        ids = {self.src.entry_id(s, e) for s, e in self.src.all_entries()}
        self.assertTrue({v["id"] for v in out["versions"]} <= ids)
        # listed in Settings as a source of its own, and removed there
        row = next(r for r in self.src.rows() if r["id"].startswith("file-"))
        self.assertEqual((row["name"], row["count"], row["fixed"]), ("Appliance file: Acme Router", 2, False))
        self.src._route_remove(self.ctx(id=row["id"]))
        self.assertFalse(any(r["id"].startswith("file-") for r in self.src.rows()))
        with mock.patch.object(self.src, "_imported_ids", return_value=[row["id"]]):
            self.src._route_remove(self.ctx(id=row["id"]))              # removed twice (two tabs): the same end, no error
        # a refused import is not kept: no row, no versions on Images
        self.store.templates = lambda: {"acmerouter": {"type": "iol"}}
        with self.assertRaisesRegex(Fail, "another kind"):
            self.src._route_type(self.ctx(text=json.dumps(dict(APPLIANCE_V4, description="other"))))
        self.assertFalse(any(r["id"].startswith("file-") for r in self.src.rows()))
        self.store.templates = lambda: {}
        with self.assertRaisesRegex(Fail, "no such source"):
            self.src._route_remove(self.ctx(id="file-../../x"))
        with self.assertRaisesRegex(Fail, "cannot be used"):            # a list where a value is: a sentence, never a 500
            self.src._route_type(self.ctx(text=json.dumps(dict(APPLIANCE_V4, versions=[{"name": "1", "images": {"hda_disk_image": "a"}, "settings": ["x"]}]))))
        with self.assertRaisesRegex(Fail, "no image this server can run"):
            self.src._route_type(self.ctx(text=json.dumps({"name": "x", "registry_version": 4, "qemu": {"arch": "aarch64"},
                                                         "images": [], "versions": []})))


class Catalogue(unittest.TestCase):
    def test_source_entries_join_the_products(self):
        store, src, core = load()
        store.templates, store.naming = (lambda: {"vios": {"product": "Cisco IOSv", "vendor": "Cisco", "type": "qemu", "cpu": 1, "ram": 1024},
                                                  "vmxvcp": {"product": "Juniper vMX VCP", "vendor": "Juniper", "type": "qemu", "cpu": 1, "ram": 2048},
                                                  "vmxvfp": {"product": "Juniper vMX VFP", "vendor": "Juniper", "type": "qemu", "cpu": 3, "ram": 4096}}), (lambda: {})
        store.index_state = lambda: ([], {"state": "none"})
        store.docker_present = lambda fresh=False: set()
        store.lab_docker_images, store.got_here = (lambda: set()), (lambda: set())
        core.jobs, core.images_installed = {}, (lambda: [{"type": "qemu", "name": "vios-15.9.3M6", "mb": 55}, {"type": "qemu", "name": "vmxvcp-18.2R1", "mb": 9}])
        own = src._own(json.load(open(src.BUILT_IN))["images"][2])
        appl = src.appliance_entries(APPLIANCE_V4)[0]
        box = src.appliance_entries(DOCKER)[0]
        store.source_entries = lambda: [(s, e, src.image_name(e), src.entry_id(s, e)) for s, e in (("twinax", own), ("abc", appl), ("abc", box))]
        with mock.patch.dict(sys.modules, {"devdefs": types.SimpleNamespace(names=lambda: ["vios"])}):
            out = store.catalogue(types.SimpleNamespace(q={}))
        by = {p["key"]: p for p in out["products"]}
        v = by["vios"]["versions"][0]
        self.assertEqual((v["installed"], v["how"], len(by["vios"]["versions"])), (True, "vendor", 1))     # installed once, not twice
        acme = by["acmerouter"]
        self.assertEqual((acme["product"], acme["addable"], acme["versions"][0]["settings"]), ("Acme Router", False, True))
        self.assertEqual([(by[k]["cpu"], by[k]["ram"]) for k in ("vios", "acmerouter")], [(1, 1024), (None, None)])   # owner 12-25
        # one part of a vMX: the whole device's numbers, never the part's alone (review of G5 part 2)
        self.assertEqual([by[k]["device"] for k in ("vmxvcp", "vios", "acmerouter")], [{"name": "vMX", "cpu": 4, "ram": 6144}, None, None])
        self.assertIn("ghcr.io/tools/box", by)
        self.assertEqual(by["ghcr.io/tools/box"]["product"], "Tool Box")

    def test_a_full_name_with_a_registry_is_offered_as_it_is(self):
        store, _, core = load()
        core.subprocess = types.SimpleNamespace(run=mock.Mock(side_effect=AssertionError("Docker Hub asked")))
        out = store.docker_search(types.SimpleNamespace(q={"q": "ghcr.io/acme/tool:1.2"}, user={}))
        self.assertEqual(out, [{"name": "ghcr.io/acme/tool:1.2", "description": "From ghcr.io", "stars": 0, "official": False, "registry": "ghcr.io"}])
        started = []
        core.subprocess = types.SimpleNamespace(STDOUT=-2, Popen=lambda cmd, **k: (started.append(cmd), types.SimpleNamespace(poll=lambda: None))[1])
        with tempfile.TemporaryDirectory() as d:
            core.DATA = d
            store.note_got = lambda *a, **k: None
            store.docker_pull(types.SimpleNamespace(user={}, body={"image": "registry.local:5000/team/tool:1"}))
        self.assertEqual(started[0][-1], "registry.local:5000/team/tool:1")


if __name__ == "__main__":
    unittest.main()

"""getimage (engine step 7, Task 4; proof X6, review focus 5; review 1, item 1): a pull by digest or a build through the
container engine on this server, a download of one dated build checked against the sha512 in the type file; an image that
is here is never got again; a download needs its size free plus the machine's reserve, goes into a folder EVE does not
list and is renamed into place whole; one that fails says why in one sentence and can be pressed again."""
import hashlib, io, json, os, shutil, sys, tarfile, tempfile, unittest, unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import getimage

DIG = "sha256:" + "e4" * 32
DNS = {"id": "svc-dns", "get": {"how": "build", "recipe": "svc-dns", "image": "twinax/svc-dns:1"}}
FRR = {"id": "frr", "get": {"how": "pull", "image": "quay.io/frrouting/frr:10.2.1", "digest": DIG}}


class Engine:
    """The container engine's API: what was asked, progress lines to answer with, the images it holds."""
    def __init__(self, lines=(), status=200, have=None):
        self.asked, self.lines, self.status, self.have = [], list(lines), status, dict(have or {})

    def __call__(self, method, path, body=None, headers=None, timeout=0):
        self.asked.append((method, path, body, headers))
        eng = self
        if method == "GET":
            name = path[len("/images/"):-len("/json")]
            st, data = (200, json.dumps({"RepoDigests": eng.have[name]}).encode()) if name in eng.have else (404, b"{}")
        else:
            st = eng.status
            data = b"".join(json.dumps(l).encode() + b"\n" for l in eng.lines)
            if st == 200 and not any("error" in l for l in eng.lines):
                if "build" in path:
                    eng.have["twinax%2Fsvc-dns%3A1"] = []
                elif "/tag?" in path:
                    eng.have["quay.io%2Ffrrouting%2Ffrr%3A10.2.1"] = [f"quay.io/frrouting/frr@{DIG}"]

        class R:
            status = st
            def __init__(self):
                self.buf = io.BytesIO(data)
            def readline(self):
                return self.buf.readline()
            def read(self, n=-1):
                return self.buf.read(n)
        return type("C", (), {"close": lambda s: None})(), R()


class Store:
    """twinax's own image store (registry.Store): what was asked, the names it lists."""
    def __init__(self, table=None, fail=None):
        self.table, self.fail, self.asked = dict(table or {}), fail, []

    def _read(self):
        return self.table

    def pull(self, image, say=None):
        import registry
        self.asked.append(("pull", image))
        if self.fail:
            raise self.fail
        name = registry.parse(image)["name"]
        self.table[name] = {"id": image.split("@")[1] if "@" in image else "sha256:" + "11" * 32}
        return {"name": name}

    def tag(self, image, name):
        self.asked.append(("tag", image, name))
        self.table[name] = dict(self.table[image])


class Jobs(unittest.TestCase):
    def setUp(self):
        getimage._jobs.clear()

    # audit 12-08, M6: without a container engine. twinax's own store pulls, and builds a recipe with the OCI runtime
    def test_a_pull_is_by_digest_then_named_and_ends_done(self):
        st, e = Store(), Engine()
        s = getimage.start("frr", FRR, engine=e, threaded=False, store=st)
        self.assertEqual(s["state"], "done")
        self.assertEqual(st.asked, [("pull", f"quay.io/frrouting/frr:10.2.1@{DIG}"), ("tag", f"quay.io/frrouting/frr@{DIG}", "quay.io/frrouting/frr:10.2.1")])
        self.assertFalse(any(a[0] == "POST" for a in e.asked))                         # the engine is never asked to get it
        self.assertTrue(getimage.installed(FRR, engine=e, store=st))

    def test_the_readable_name_on_another_image_is_not_installed(self):
        st = Store({"quay.io/frrouting/frr:10.2.1": {"id": "sha256:" + "00" * 32}})
        e = Engine(have={"quay.io%2Ffrrouting%2Ffrr%3A10.2.1": ["quay.io/frrouting/frr@sha256:" + "00" * 32]})
        self.assertFalse(getimage.installed(FRR, engine=e, store=st))

    def test_an_image_that_is_here_is_never_got_again(self):
        for st, e in ((Store({"twinax/svc-dns:1": {"id": "x"}}), Engine()), (Store(), Engine(have={"twinax%2Fsvc-dns%3A1": []}))):
            with self.assertRaises(getimage.Already):                                     # in the store, or in EVE's engine
                getimage.start("svc-dns", DNS, engine=e, threaded=False, store=st)
            self.assertEqual(st.asked, [])

    def test_a_build_is_the_recipe_built_by_twinax_itself(self):
        st, got = Store(), []
        def build(recipe_dir, name, store, work, say=None):
            got.append((os.path.basename(recipe_dir), name, store))
            store.table[name] = {"id": "built"}
        with unittest.mock.patch("ocibuild.build", build), unittest.mock.patch.dict(sys.modules, {"core": type(sys)("core")}):
            sys.modules["core"].DATA = "/nonexistent"
            self.assertEqual(getimage.start("svc-dns", DNS, engine=Engine(), threaded=False, store=st)["state"], "done")
        self.assertEqual(got, [("svc-dns", "twinax/svc-dns:1", st)])

    def test_a_failure_says_why_in_one_sentence_and_can_be_pressed_again(self):
        import registry
        st, e = Store(fail=registry.RegistryError("quay.io: no such host")), Engine()
        s = getimage.start("frr", FRR, engine=e, threaded=False, store=st)
        self.assertEqual(s["state"], "failed")
        self.assertIn("no such host", s["reason"])
        self.assertFalse(getimage.installed(FRR, engine=e, store=st))
        st.fail = None
        self.assertEqual(getimage.start("frr", FRR, engine=e, threaded=False, store=st)["state"], "done")
        bad = {"get": {"how": "build", "recipe": "no-such-recipe", "image": "twinax/x:1"}}
        self.assertIn("no recipe", getimage.start("x", bad, engine=e, threaded=False, store=Store())["reason"])

    def test_a_guide_type_starts_nothing(self):
        s = getimage.start("vyos", {"get": {"how": "guide", "url": "https://vyos.net/get/", "text": "x"}}, threaded=False)
        self.assertEqual((s["state"], s["guide"]["url"]), ("idle", "https://vyos.net/get/"))

    def test_bad_names_are_refused_before_anything_runs(self):
        for t in ({"get": {"how": "pull", "image": "Bad Image"}}, {"get": {"how": "pull", "image": "a/b:1", "digest": "md5:x"}},
                  {"get": {"how": "download", "image": "x", "file": "../y", "url": "https://a/b", "sha512": "a" * 128}},
                  {"get": {"how": "download", "image": "x", "file": "y", "url": "http://plain/b", "sha512": "a" * 128}},
                  {"get": {"how": "download", "image": "x", "file": "y", "url": "https://a/b"}}, {"get": {}}):
            with self.assertRaises(ValueError):
                getimage.start("t", t, engine=Engine(), threaded=False)
        self.assertTrue(getimage.IMAGE_OK.match("quay.io/frrouting/frr:10.2.1@" + DIG))


class Download(unittest.TestCase):
    def setUp(self):
        getimage._jobs.clear()
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.body = b"QFI\xfb" + b"x" * 3000
        self.t = {"get": {"how": "download", "image": "linux-twinax-debian-12-20261117-2665", "file": "virtioa.qcow2",
                          "url": "https://example.org/debian-12-genericcloud-amd64-20261117-2665.qcow2",
                          "sha512": hashlib.sha512(self.body).hexdigest()}}
        self.seen = []

    def opener(self, body=None, length=True, where=None):
        def open_(url):
            data = self.body if body is None else body
            r = io.BytesIO(data)
            r.headers = {"Content-Length": str(len(data))} if length else {}
            r.geturl = lambda: where or url
            if os.path.isdir(self.d):
                self.seen.append(sorted(os.listdir(self.d)))
            return r
        return open_

    def start(self, **kw):
        kw.setdefault("free", lambda d: 10 << 30)
        kw.setdefault("keep", 1 << 20)
        return getimage.start("linux-host", self.t, qemu_dir=self.d, threaded=False, **kw)

    def test_a_download_that_matches_its_sha512_is_renamed_into_place_whole(self):
        s = self.start(opener=self.opener())
        self.assertEqual(s["state"], "done")
        self.assertEqual(os.listdir(self.d), ["linux-twinax-debian-12-20261117-2665"])
        self.assertEqual(os.listdir(os.path.join(self.d, "linux-twinax-debian-12-20261117-2665")), ["virtioa.qcow2"])
        self.assertTrue(getimage.installed(self.t, qemu_dir=self.d))

    def test_downloads_land_in_twinax_folder_and_eves_copy_counts(self):
        """DEC-A item 3: a download goes to twinax's own image folder (made when missing); an image EVE's folder already
        holds is installed and never fetched again."""
        import imagepaths
        self.assertEqual(getimage.QEMU_DIR, os.path.join(imagepaths.IMAGES_ROOT, "qemu"))
        self.assertEqual(getimage.LEGACY_QEMU, os.path.join(imagepaths.LEGACY, "qemu"))
        new, old = os.path.join(self.d, "twinax", "qemu"), os.path.join(self.d, "addons", "qemu")
        os.makedirs(os.path.join(old, self.t["get"]["image"]))
        self.assertFalse(getimage.installed(self.t, qemu_dir=new, legacy=old))
        open(os.path.join(old, self.t["get"]["image"], "virtioa.qcow2"), "wb").close()
        self.assertTrue(getimage.installed(self.t, qemu_dir=new, legacy=old))
        guide = {"base": "linux", "get": {"how": "guide"}}
        self.assertTrue(getimage.installed(guide, qemu_dir=new, legacy=old))       # a folder of that family, in EVE's
        self.assertFalse(getimage.installed(guide, qemu_dir=new, legacy=None))
        s = getimage.start("linux-host", self.t, qemu_dir=new, threaded=False, opener=self.opener(), free=lambda d: 10 << 30,
                           keep=1 << 20)                                                # twinax's folder does not exist yet
        self.assertEqual(s["state"], "done", s)
        self.assertEqual(os.listdir(new), [self.t["get"]["image"]])

    def test_while_it_downloads_the_image_folder_does_not_exist(self):
        seen = []
        real = getimage._set
        def spy(tid, **kw):
            if kw.get("done"):
                seen.append(sorted(os.listdir(self.d)))
            real(tid, **kw)
        getimage._set = spy
        try:
            self.start(opener=self.opener())
        finally:
            getimage._set = real
        self.assertTrue(seen)
        self.assertTrue(all(len(n) == 1 and n[0].startswith(".twinax-get-") for n in seen), seen)   # EVE lists <template>-* only

    def test_the_image_is_on_the_disk_before_it_is_called_whole(self):
        """Review 2, item 2: the file is flushed and synced before its checksum is compared, then its folder, the rename,
        and the folder above: after a crash it is whole or not there."""
        synced = []
        real = os.fsync
        with unittest.mock.patch.object(getimage.os, "fsync", lambda fd: (synced.append(os.readlink(f"/proc/self/fd/{fd}")), real(fd))[1]):
            self.assertEqual(self.start(opener=self.opener())["state"], "done")
        self.assertTrue(synced[0].endswith("virtioa.qcow2"))
        self.assertIn(".twinax-get-", synced[1])
        self.assertEqual(synced[-1], os.path.realpath(self.d))          # the folder above last (durable syncs the rename too)

    def test_a_download_cut_by_a_restart_is_swept_and_folders_are_never_shared(self):
        os.makedirs(os.path.join(self.d, ".twinax-get-linux-twinax-debian-12-x"))
        os.makedirs(os.path.join(self.d, "linux-other"))
        self.assertEqual(getimage.sweep(self.d), [".twinax-get-linux-twinax-debian-12-x"])
        self.assertEqual(os.listdir(self.d), ["linux-other"])
        a = []
        real = getimage.tempfile.mkdtemp
        with unittest.mock.patch.object(getimage.tempfile, "mkdtemp", lambda **kw: (a.append(kw), real(**kw))[1]):
            self.start(opener=self.opener())
        self.assertEqual(a, [{"prefix": ".twinax-get-", "dir": self.d}])

    def test_a_download_that_does_not_match_leaves_nothing(self):
        s = self.start(opener=self.opener(body=b"QFI\xfb" + b"y" * 3000))
        self.assertEqual(s["state"], "failed")
        self.assertIn("checksum", s["reason"])
        self.assertEqual(os.listdir(self.d), [])

    def test_never_over_an_image_that_is_here(self):
        os.makedirs(os.path.join(self.d, "linux-twinax-debian-12-20261117-2665"))
        open(os.path.join(self.d, "linux-twinax-debian-12-20261117-2665", "virtioa.qcow2"), "w").write("in use")
        with self.assertRaises(getimage.Already):
            self.start(opener=self.opener())
        self.assertEqual(open(os.path.join(self.d, "linux-twinax-debian-12-20261117-2665", "virtioa.qcow2")).read(), "in use")

    def test_an_empty_folder_a_failed_pull_left_takes_the_download(self):
        """G5 12-24 (second review): Get said "already here" over an empty folder a failed index pull had left."""
        os.makedirs(os.path.join(self.d, "linux-twinax-debian-12-20261117-2665"))
        s = self.start(opener=self.opener())
        self.assertEqual(s["state"], "done")
        self.assertEqual(os.listdir(os.path.join(self.d, "linux-twinax-debian-12-20261117-2665")), ["virtioa.qcow2"])

    def test_a_guide_types_image_is_a_folder_with_a_disk(self):
        """G5 12-24 (review): a guide type counted any non-empty folder of its family, notes only included."""
        os.makedirs(os.path.join(self.d, "vyos-1.5"))
        open(os.path.join(self.d, "vyos-1.5", "readme.txt"), "w").close()
        guide = {"base": "vyos", "get": {"how": "guide"}}
        self.assertFalse(getimage.installed(guide, qemu_dir=self.d, legacy=None))
        open(os.path.join(self.d, "vyos-1.5", "virtioa.qcow2"), "w").close()
        self.assertTrue(getimage.installed(guide, qemu_dir=self.d, legacy=None))

    def test_not_enough_free_disk_or_no_size_fetches_nothing(self):
        s = self.start(opener=self.opener(), free=lambda d: len(self.body) + (1 << 20))     # 1.1 x size + reserve is more
        self.assertEqual(s["state"], "failed")
        self.assertIn("not enough free disk", s["reason"])
        s = self.start(opener=self.opener(length=False))
        self.assertIn("did not say how large", s["reason"])
        s = self.start(opener=self.opener(where="http://mirror.example/x"))
        self.assertIn("https", s["reason"])
        self.assertEqual(os.listdir(self.d), [])

    def test_the_shipped_debian_type_is_a_dated_build_with_its_sha512(self):
        import devtypes
        t = devtypes.Store(tempfile.mkdtemp(), shipped_dir=os.path.join(HERE, "..", "..", "devtypes")).get("linux-host")
        g = t["get"]
        self.assertRegex(g["url"], r"/bookworm/(\d{8}-\d{4})/debian-12-genericcloud-amd64-\1\.qcow2$")
        self.assertTrue(g["image"].endswith(g["url"].split("/")[-2]))            # the build id in the folder name
        self.assertRegex(g["sha512"], r"^[0-9a-f]{128}$")
        self.assertRegex(devtypes.Store(tempfile.mkdtemp(), shipped_dir=os.path.join(HERE, "..", "..", "devtypes")).get("frr")["get"]["digest"],
                         r"^sha256:[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()

import importlib.util, io, unittest.mock, json, os, sys, tempfile, types, unittest, zipfile

HERE = os.path.dirname(__file__)
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, ROOT)
fake_core = types.ModuleType("core")
fake_core.EXTRA_ROUTES = {}


class FakeFail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


fake_core.Fail = FakeFail
_previous_core = sys.modules.pop("core", None)
sys.modules["core"] = fake_core
spec = importlib.util.spec_from_file_location("catalogue_under_test", os.path.join(ROOT, "catalogue.py"))
cat = importlib.util.module_from_spec(spec)     # a private copy bound to this fake core
spec.loader.exec_module(cat)
sys.modules.pop("core", None)
if _previous_core is not None:
    sys.modules["core"] = _previous_core

Fail = FakeFail
UNL = b'<?xml version="1.0"?><lab name="x"><topology><nodes/></topology></lab>'
DOC = json.load(open(os.path.join(ROOT, "catalogue", "labs.json"), encoding="utf-8"))
HOSTS = DOC["hosts"]


class Schema(unittest.TestCase):
    def test_entries(self):
        self.assertTrue(DOC["labs"])
        ids = [e["id"] for e in DOC["labs"]]
        self.assertEqual(len(ids), len(set(ids)))
        for e in DOC["labs"]:
            for k in ("id", "title", "tags", "source", "repo", "author", "licence", "licence_url", "images"):
                self.assertIn(k, e, e["id"])
            self.assertIsInstance(e["tags"], list)
            self.assertTrue(cat._ID.fullmatch(e["id"]), e["id"])
            if cat.downloadable(e):
                self.assertTrue(e["url"].endswith((".yaml", ".unl", ".zip")), e["id"])
                cat.check_url(e["url"], HOSTS)          # every shipped URL is https on a listed host

    def test_gpl_never_downloadable(self):
        self.assertFalse(cat.downloadable({"url": "https://github.com/x.yaml", "licence": "GPL-3.0"}))
        self.assertFalse(cat.downloadable({"url": "https://github.com/x.yaml", "licence": "AGPL-3.0"}))
        self.assertFalse(cat.downloadable({"url": "https://github.com/x.yaml", "licence": "MIT", "link_only": True}))

    def test_every_example_lab_installs_with_one_click(self):
        """D8: the catalogue ("Example labs") lists only labs twinax may download: each has an author, a licence and its
        link, a credit line when the licence asks for one, and a download on an allowed host. Link-only labs are not shown."""
        for e in DOC["labs"]:
            self.assertTrue(cat.downloadable(e), e["id"])
            self.assertTrue(e["author"].strip() and e["licence"].strip(), e["id"])
            self.assertTrue(e["licence_url"].startswith("https://"), e["id"])
            cat.check_url(e["url"], HOSTS)
            if e["licence"] in ("MIT", "Apache-2.0", "CC BY 4.0"):
                self.assertTrue(e.get("credit") or e["author"], e["id"])
        self.assertFalse(any("GPL" in e["licence"].upper() for e in DOC["labs"]))

    def test_list_hides_urls(self):
        out = cat.r_list(None)
        self.assertEqual(len(out["labs"]), len(DOC["labs"]))
        self.assertTrue(all("url" not in e for e in out["labs"]))
        self.assertEqual(sum(e["downloadable"] for e in out["labs"]), sum(cat.downloadable(e) for e in DOC["labs"]))

    def test_list_uses_topic_tags(self):
        out = cat.r_list(None)["labs"]
        tags = {t for lab in out for t in lab["tags"]}
        self.assertIn("OSPF", tags)
        raw = {"labs": [{"id": "x", "tags": ["CE-SEGURIDAD", "CE-REDES", "ROUTE", "2020", "OSPF", "OSPF"]}]}
        with unittest.mock.patch.object(cat, "load", lambda path=None: raw):      # the source tags are mapped to topics
            self.assertEqual(cat.r_list(None)["labs"][0]["tags"], ["security", "networking", "routing", "OSPF"])
        self.assertFalse({"2020", "rytitu", "CE-REDES", "CE-SEGURIDAD", "ROUTE", "practicas_extras"} & tags)
        self.assertTrue(all(len(lab["tags"]) == len(set(lab["tags"])) for lab in out))


class Download(unittest.TestCase):
    def test_host_allow_list(self):
        with self.assertRaises(Fail):
            cat.check_url("http://github.com/a.zip", HOSTS)
        with self.assertRaises(Fail):
            cat.check_url("https://evil.example/a.zip", HOSTS)
        with self.assertRaises(Fail):
            cat.check_url("https://github.com.evil.example/a.zip", HOSTS)
        with self.assertRaises(Fail):
            cat.download("https://evil.example/a.zip", HOSTS, opener=object())
        self.assertTrue(cat.check_url("https://github.com/a.zip", HOSTS))

    def test_redirect_must_stay_on_list(self):
        h = cat._Redirects(HOSTS)
        import urllib.request
        req = urllib.request.Request("https://github.com/a.zip")
        with self.assertRaises(Fail):
            h.redirect_request(req, None, 302, "Found", {}, "https://evil.example/x")
        with self.assertRaises(Fail):
            h.redirect_request(req, None, 302, "Found", {}, "http://objects.githubusercontent.com/x")

    def test_size_cap(self):
        class Resp:
            def __init__(self, data, length=None):
                self.b, self.headers = io.BytesIO(data), {"Content-Length": str(length if length is not None else len(data))}

            def read(self, n):
                return self.b.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        class Opener:
            def __init__(self, r):
                self.r = r

            def open(self, req, timeout=None):
                return self.r

        ok = cat.download("https://github.com/a.yaml", HOSTS, cap=100, opener=Opener(Resp(b"x" * 100)))
        self.assertEqual(len(ok), 100)
        with self.assertRaises(Fail) as e:
            cat.download("https://github.com/a.yaml", HOSTS, cap=100, opener=Opener(Resp(b"x" * 101)))
        self.assertEqual(e.exception.code, 413)
        with self.assertRaises(Fail) as e:                  # a source that lies about Content-Length
            cat.download("https://github.com/a.yaml", HOSTS, cap=100, opener=Opener(Resp(b"x" * 500, length=5)))
        self.assertEqual(e.exception.code, 413)


class HandOff(unittest.TestCase):
    CAT = {"hosts": ["github.com"], "labs": [
        {"id": "mit-lab", "url": "https://github.com/a/b.zip", "licence": "MIT"},
        {"id": "gpl-lab", "url": "https://github.com/a/c.zip", "licence": "GPL-3.0"},
        {"id": "no-url", "licence": "MIT"}]}

    def test_import_hand_off(self):
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("dir/one.yaml", UNL)
        seen = {}

        def fetch(url, hosts):
            seen["url"], seen["hosts"] = url, hosts
            return z.getvalue()

        got = []
        made = cat.get_lab(self.CAT, "mit-lab", "/", fetch=fetch, importer=lambda d: got.append(d) or ["/x.yaml"])
        self.assertEqual(made, ["/x.yaml"])
        self.assertEqual(seen, {"url": "https://github.com/a/b.zip", "hosts": ["github.com"]})
        self.assertEqual(got, [z.getvalue()])

    def test_refusals(self):
        def fetch(url, hosts):
            raise AssertionError("must not download")
        for lab_id, code in (("gpl-lab", 403), ("no-url", 403), ("missing", 404)):
            with self.assertRaises(Fail) as e:
                cat.get_lab(self.CAT, lab_id, "/", fetch=fetch)
            self.assertEqual(e.exception.code, code, lab_id)
        with self.assertRaises(Fail) as e:
            cat.get_lab(self.CAT, "mit-lab", "/", fetch=lambda u, h: b"junk", importer=lambda d: [])
        self.assertEqual(e.exception.code, 400)
        with self.assertRaises(Fail) as e:
            cat.get_lab(self.CAT, "mit-lab", "/", fetch=lambda u, h: b"junk", importer=lambda d: 1 / 0)
        self.assertEqual(e.exception.code, 400)

    def test_credit_is_added_to_each_imported_lab_description(self):
        source = b'<lab name="x"><description>Original &amp; useful</description><topology/></lab>'
        entry = {"id": "credited", "url": "https://github.com/x", "licence": "CC BY 4.0", "credit": "Lab by Example & Co"}
        received = []
        labs = types.SimpleNamespace(abs_path=lambda folder: folder,
                                     add_lab=lambda folder, name, data: received.append(data) or "/" + name)
        store = types.SimpleNamespace(extract_labs=lambda data: [("one.yaml", source), ("two.yaml", source)])
        with unittest.mock.patch.dict(sys.modules, labs=labs, store=store):
            cat.get_lab({"labs": [entry], "hosts": ["github.com"]}, "credited", "/", fetch=lambda u, h: b"archive")
        self.assertEqual(len(received), 2)
        for data in received:
            desc = cat.labstore.parse(data).tree.findtext("description")
            self.assertIn("Original & useful", desc)
            self.assertIn(entry["credit"], desc)

    def test_credit_does_not_duplicate_existing_attribution(self):
        credit = "Lab by Example"
        data = b'<lab name="x"><description>Lab by Example</description></lab>'
        self.assertEqual(cat.labstore.parse(cat.with_credit(data, credit)).tree.findtext("description"), credit)
        lab = cat.labstore.parse(data)
        lab.beside = {"cables": {"lab": {"shape": "curved"}}}
        got = cat.labstore.parse(cat.with_credit(lab.to_yaml().encode(), credit + " two"))
        self.assertEqual(got.beside, lab.beside, "what a lab file carries beside the lab stays")




def _load_labs():
    """labs.py bound to a fake core and stub engine/live/store, so summary() and preview() can be compared."""
    core = types.ModuleType("core")
    core.EXTRA_ROUTES, core.Fail, core.DATA = {}, FakeFail, "/nonexistent"
    stubs = {n: types.ModuleType(n) for n in ("engine", "live", "store")}
    saved = {n: sys.modules.get(n) for n in ("core", "unl", "engine", "live", "store")}
    sys.modules.update(core=core, **stubs)
    sys.modules.pop("unl", None)
    sys.path.insert(0, ROOT)
    try:
        sp = importlib.util.spec_from_file_location("labs_under_test", os.path.join(ROOT, "labs.py"))
        m = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(m)
        return m
    finally:
        sys.path.remove(ROOT)
        for n, v in saved.items():
            sys.modules.pop(n, None)
            if v is not None:
                sys.modules[n] = v


SAMPLE = os.path.join(HERE, "fixtures", "sample.unl")


class Previews(unittest.TestCase):
    ENTRY = {"id": "demo", "url": "https://github.com/a/b.yaml", "licence": "MIT"}
    CAT = {"hosts": ["github.com"], "labs": [ENTRY]}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cat.CACHE_DIR = self.tmp.name
        self.addCleanup(setattr, cat, "CACHE_DIR", None)
        self.labs = _load_labs()
        self.data = open(SAMPLE, "rb").read()
        self.extract = lambda d: [("x.yaml", d)]

    def refresh(self, fetch, now=1000.0, e=None):
        return cat.refresh(self.CAT, e or self.ENTRY, fetch=fetch, extract=self.extract, thumber=self.labs.preview, now=now)

    def test_thumb_matches_landing_summary(self):
        got = self.labs.preview(self.data)
        want = self.labs.summary(SAMPLE)
        self.assertEqual(got["thumb"], want["thumb"])
        self.assertEqual(got["nodes"], want["nodes"])
        self.assertIsInstance(got["images"], list)

    def test_preview_remembers_image_types_for_exact_status(self):
        p = cat.build_preview(self.data, extract=self.extract, thumber=self.labs.preview)
        self.assertEqual(p["image_types"], {"fortinet-FGT-v7.2.4": ["qemu"]})

    def test_credit_survives_real_lab_import(self):
        self.labs.core.LABS = self.tmp.name
        credit = "Lab by Example (https://example.org), CC BY 4.0"
        data = cat.with_credit(self.data, credit)
        path = self.labs.add_lab(self.tmp.name, "sample.unl", data)
        self.assertEqual(self.labs.labstore.tree(os.path.join(self.tmp.name, path.lstrip("/"))).getroot().findtext("description"), credit)

    def test_cache_miss_hit_and_expiry(self):
        calls = []

        def fetch(url, hosts, **kw):
            calls.append(kw)
            return self.data

        self.assertTrue(self.refresh(fetch, now=1000.0))
        c = cat.read_cache("demo")
        self.assertEqual(c["thumb"], self.labs.summary(SAMPLE)["thumb"])
        self.assertNotIn("<lab", open(cat.cache_file("demo")).read())      # the lab file itself is never stored
        self.assertFalse(self.refresh(fetch, now=1000.0 + 3600))            # fresh: no download
        self.assertEqual(len(calls), 1)
        self.assertTrue(self.refresh(fetch, now=1000.0 + cat.RECHECK + 1))  # expired: checked again
        self.assertEqual(len(calls), 2)
        self.assertIn("since", calls[1])

    def test_not_modified_keeps_cache(self):
        self.refresh(lambda u, h, **kw: self.data, now=1000.0)

        def fetch(u, h, **kw):
            raise Fail(304, "not modified")
        later = 1000.0 + cat.RECHECK + 5
        self.assertTrue(self.refresh(fetch, now=later))
        c = cat.read_cache("demo")
        self.assertEqual(c["checked"], later)
        self.assertTrue(c["thumb"])

    def test_old_cache_is_refetched_without_conditional_headers(self):
        cat.write_cache("demo", {"checked": 1, "etag": "old", "thumb": {}, "images": []})
        calls = []
        self.assertTrue(self.refresh(lambda u, h, **kw: calls.append(kw) or self.data, now=2))
        self.assertNotIn("since", calls[0])
        self.assertEqual(cat.read_cache("demo")["image_types"], {"fortinet-FGT-v7.2.4": ["qemu"]})

    def test_archive_with_unl(self):
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("readme.txt", "x")
            f.writestr("dir/one.yaml", self.data)
        core = types.ModuleType("core")
        core.EXTRA_ROUTES, core.Fail, core.DATA, core.ADDONS = {}, FakeFail, "/nonexistent", "/nonexistent"
        with unittest.mock.patch.dict(sys.modules, core=core), unittest.mock.patch.object(sys, "path", [ROOT] + sys.path):
            sp = importlib.util.spec_from_file_location("store_for_cat", os.path.join(ROOT, "store.py"))
            store = importlib.util.module_from_spec(sp)
            sp.loader.exec_module(store)
        p = cat.build_preview(z.getvalue(), extract=store.extract_labs, thumber=self.labs.preview)
        self.assertEqual(p["thumb"], self.labs.summary(SAMPLE)["thumb"])

    def test_failures_leave_no_thumb(self):
        for bad in (lambda u, h, **kw: (_ for _ in ()).throw(Fail(502, "down")),
                    lambda u, h, **kw: b"not xml",
                    lambda u, h, **kw: 1 / 0):
            self.assertFalse(self.refresh(bad))
        self.assertIsNone(cat.read_cache("demo"))
        self.assertFalse(os.path.exists(cat.cache_file("demo")))

    def test_list_adds_thumb_only_when_cached(self):
        e = DOC["labs"][0]
        self.assertNotIn("thumb", [x for x in cat.r_list(None)["labs"] if x["id"] == e["id"]][0])
        cat.write_cache(e["id"], {"checked": 1, "thumb": {"nodes": [], "nets": {}, "ids": [], "links": []}, "nodes": 3, "images": ["a"]})
        got = [x for x in cat.r_list(None)["labs"] if x["id"] == e["id"]][0]
        self.assertEqual((got["nodes"], got["images"]), (3, ["a"]))
        self.assertNotIn("url", got)

    def test_gpl_entries_are_previewed_but_not_downloadable(self):
        gpl = {"id": "gpl-demo", "url": "https://github.com/a/c.yaml", "licence": "GPL-3.0"}
        self.assertTrue(self.refresh(lambda u, h, **kw: self.data, e=gpl))
        self.assertFalse(cat.downloadable(gpl))


if __name__ == "__main__":
    unittest.main()

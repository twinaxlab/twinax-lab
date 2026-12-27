"""Audit 2026-12-04, section C of audit-CLOSE-plan.md: the text and data items, checked offline.
CB-35/LG-23 naming.json; LG-20 Carbon change notices; CB-25, CB-40, R-6, R-7, R-8 NOTICE lines; CB-34 SECURITY.md;
CB-24, LG-17, R-7 the Example labs (source, revision, hash, own image) and what an imported lab keeps of them."""
import hashlib, importlib.util, json, os, re, sys, types, unittest
import xml.etree.ElementTree as ET

EV = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, EV)
import labstore
REPO = os.path.dirname(EV)
read = lambda *p: open(os.path.join(*p), encoding="utf-8").read()


class FakeFail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def load_catalogue():
    core = types.ModuleType("core")
    core.EXTRA_ROUTES, core.Fail = {}, FakeFail
    prev = sys.modules.pop("core", None)
    sys.modules["core"] = core
    try:
        spec = importlib.util.spec_from_file_location("catalogue_close_c", os.path.join(EV, "catalogue.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    finally:
        sys.modules.pop("core", None)
        if prev is not None:
            sys.modules["core"] = prev
    return m


class Texts(unittest.TestCase):
    def test_naming_table_is_plain_product_names(self):
        names = json.load(open(os.path.join(EV, "naming.json")))
        self.assertEqual(len(names), 88)
        for k, v in names.items():
            self.assertNotRegex(v, r"[<>]", k)                                  # no HTML fragments (CB-35, LG-23)
            self.assertEqual(v, v.strip(), k)
        self.assertEqual(names["vios"], "Cisco vIOS")                          # exact device names (owner's rule)
        self.assertEqual(names["viosl2"], "Cisco vIOS-L2")
        self.assertEqual(names["xrv9k"], "Cisco IOS XRv 9000")

    def test_each_carbon_icon_carries_its_change_notice(self):
        d = os.path.join(EV, "symbols")
        files = [f for f in os.listdir(d) if f.startswith("twinax-carbon-")]
        self.assertEqual(len(files), 35)
        for f in files:
            t = read(d, f)
            self.assertRegex(t, r"^<svg[^>]*><!-- IBM Carbon icon .*Apache License 2\.0.*recoloured by twinax lab\. -->", f)
            ET.fromstring(t)                                                    # still a valid SVG

    def test_notice_lines(self):
        n = " ".join(read(EV, "NOTICE").split())                               # wrapped lines read as one
        for must in ("twinax runs on its own, with device definitions of its own",                              # final audit B-001
                     "www/vendor/xterm.js", "LICENSE-xterm.txt", "nothing is fetched from a CDN",           # CB-40, CB-39
                     "MUSL-COPYRIGHT", "BUILD-MANIFEST.tsv",                                                 # R-7
                     "@iconify-json/carbon 1.2.30", "ad5d6e1b988495b1741950e9e8d6201b90224483",              # R-7 icon revisions
                     "bacc0e65a7d58b74476ce07cc9c55b0388a526e3", "Red Hat Text 1.030", "JetBrains Mono 2.211",   # R-7 font revisions
                     "share/doc/twinax-qemu/", ".sources/",                                                     # R-6
                     "trademarks of their owners", "GPL-2.0-only", "THIRD-PARTY-LICENSES.txt"):              # R-8, eBPF, CB-06
            self.assertIn(must, n)
        self.assertNotIn("gns3-affinity-{circle", n)
        for f in ("TRADEMARKS.md",):
            self.assertIn("trademarks of their owners", read(REPO, f))
        self.assertIn("trademarks of their owners", read(EV, "README.md"))

    def test_security_policy(self):
        s = read(REPO, "SECURITY.md")
        for must in ("## Reporting a vulnerability", "Report a vulnerability", "## What a twinax server collects",
                     "runs fully offline", "no telemetry", "## What a twinax server keeps locally", "90 days"):
            self.assertIn(must, s)


class ExampleLabs(unittest.TestCase):
    DOC = json.load(open(os.path.join(EV, "catalogue", "labs.json"), encoding="utf-8"))

    def test_every_lab_has_its_revision_hash_and_copyright(self):
        for e in self.DOC["labs"]:
            self.assertRegex(e["sha256"], r"^[0-9a-f]{64}$", e["id"])
            self.assertRegex(e["commit"], r"^[0-9a-f]{40}$", e["id"])
            self.assertEqual(e["checked"], "2026-12-04")
            self.assertTrue(e["copyright"].startswith("Copyright"), e["id"])
            self.assertTrue(e["credit"], e["id"])                               # MIT and Apache labs are credited too
            if e["url"].startswith("https://raw.githubusercontent.com/"):       # a branch moves; a commit does not
                self.assertIn("/" + e["commit"] + "/", e["url"], e["id"])

    def test_free_image_labs_first_and_vendor_labs_marked(self):
        own = [e["own_image"] for e in self.DOC["labs"]]
        self.assertIsInstance(own[0], bool)
        self.assertFalse(own[0])
        self.assertEqual(own, sorted(own))                                      # every False before every True
        for e in self.DOC["labs"]:
            free = all(i.lower().startswith("mikrotik-") for i in e["images"])
            self.assertEqual(e["own_image"], not free, e["id"])

    def test_an_import_keeps_source_licence_and_revision_and_a_changed_file_is_refused(self):
        cat = load_catalogue()
        unl = b'<lab name="x"><description>Original</description><topology/></lab>'
        e = {"id": "one", "url": "https://github.com/a/b.yaml", "licence": "MIT", "licence_url": "https://x/LICENSE",
             "repo": "https://github.com/a/b", "commit": "c" * 40, "sha256": hashlib.sha256(unl).hexdigest(),
             "copyright": "Copyright (c) 2024 A", "credit": "Lab by A (https://github.com/a/b), MIT", "author": "A"}
        got = []
        labs = types.SimpleNamespace(abs_path=lambda f: f, add_lab=lambda folder, name, data: got.append(data) or "/" + name)
        store = types.SimpleNamespace(extract_labs=lambda d: [("x.yaml", d)])
        with unittest.mock.patch.dict(sys.modules, labs=labs, store=store):
            cat.get_lab({"labs": [e], "hosts": ["github.com"]}, "one", "/", fetch=lambda u, h: unl)
            said = lambda data: labstore.parse(data).tree.getroot().findtext("description")        # a lab file of twinax's own (ar28)
            desc = said(got[0])
            for must in ("Original", e["credit"], "Source: https://github.com/a/b at commit " + "c" * 40,
                         "file sha256 " + e["sha256"], "Licence: MIT (https://x/LICENSE); Copyright (c) 2024 A"):
                self.assertIn(must, desc)
            again = said(cat.with_credit(got[0], cat.source_text(e)))
            self.assertEqual(again, desc)                                       # a re-import adds nothing twice
            with self.assertRaises(FakeFail) as x:
                cat.get_lab({"labs": [e], "hosts": ["github.com"]}, "one", "/", fetch=lambda u, h: unl + b" ")
            self.assertEqual(x.exception.code, 409)


import unittest.mock  # noqa: E402  (used above through unittest.mock)

if __name__ == "__main__":
    unittest.main()

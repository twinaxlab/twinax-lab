"""Review ar20 (12-14): what a folder-locked account is told about other people. An /admin/ route without its admin check
listed every account and the lab it joined; the status rows named every running device's lab path."""
import ast, glob, os, re, sys, unittest
from unittest.mock import patch

EV = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, EV)
with patch("os.makedirs"):                      # core makes its folders under /opt at import
    import core
import policy                                   # noqa: E402

PUBLIC = {("GET", "/admin/brand")}              # the sign-in page's name and logo: shown before anyone signs in


class AdminRoutesAskForAnAdmin(unittest.TestCase):
    def test_every_admin_route_checks_the_role_first(self):
        found, bare = 0, []
        for f in glob.glob(os.path.join(EV, "*.py")):
            src = open(f, encoding="utf-8").read()
            defs = {n.name: ast.get_source_segment(src, n) for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)}
            for m, path, h in re.findall(r'EXTRA_ROUTES\[\("([A-Z]+)", "(/admin/[^"]+)"\)\] = (.+)', src):
                found += 1
                if (m, path) in PUBLIC:
                    continue
                name = h.strip().split(".")[-1]
                body = defs.get(name) if re.fullmatch(r"[\w.]+", h.strip()) else h
                if body is None:                # a handler from another module: judged where it is defined
                    body = next((s for g in glob.glob(os.path.join(EV, "*.py")) for s in [open(g, encoding="utf-8").read()]
                                 if re.search(rf"^def {name}\(", s, re.M)), "")
                    body = body[body.find(f"def {name}("):][:800]
                if not re.search(r"need_admin|_admin\(", body or ""):
                    bare.append(f"{m} {path} ({os.path.basename(f)})")
        self.assertGreater(found, 10)
        self.assertEqual(bare, [])


class StatusRows(unittest.TestCase):
    ROWS = {"running": [{"lab": "/bob/exam.yaml", "name": "R1"}, {"lab": "/alice/mine.yaml", "name": "PC1"},
                        {"lab": "/Shared/s.yaml", "name": "S"}], "cpus": 8}

    def test_a_locked_account_sees_only_its_own_running_devices(self):
        with patch.object(policy, "rule", lambda u: {"role": "editor", "folder_lock": True, "home": "/alice"}):
            got = core.own_rows(self.ROWS, {"username": "alice", "folder": "/alice"})
        self.assertEqual([r["name"] for r in got["running"]], ["PC1", "S"])
        self.assertEqual(got["cpus"], 8)

    def test_an_admin_sees_every_row_and_unreadable_rules_show_none(self):
        with patch.object(policy, "rule", lambda u: {"role": "admin"}):
            self.assertEqual(len(core.own_rows(self.ROWS, {"username": "root"})["running"]), 3)
        with patch.object(policy, "listing_filter", side_effect=OSError("torn")):
            self.assertEqual(core.own_rows(self.ROWS, {"username": "alice"})["running"], [])


class FolderAboveHome(unittest.TestCase):
    def test_a_folder_above_a_twinaxed_home_is_listed_never_used(self):
        r = {"role": "editor", "folder_lock": True, "home": "/class/alice"}
        with patch.object(policy, "rule", lambda u: r), patch.object(policy, "quota_ok", lambda *a: (True, "")):
            d = lambda m, p, body=None: policy.decide("alice", "/", "0", m, p, body)[0]
            self.assertTrue(d("GET", "/api/folders/class"))
            self.assertFalse(d("GET", "/api/folders/classic"))
            self.assertFalse(d("GET", "/api/folders/class/bob"))
            self.assertFalse(d("POST", "/api/folders/class"))
            self.assertFalse(d("GET", "/api/labs/class/x.unl"))
            self.assertFalse(policy.listing_filter("alice", "/")("/class/x.yaml", True))
        # an old rule without a pinned home takes the last folder listed as its home: one above would widen the lock
        old = {"role": "editor", "folder_lock": True}
        with patch.object(policy, "rule", lambda u: old), patch.object(policy, "quota_ok", lambda *a: (True, "")):
            self.assertFalse(policy.decide("alice", "/class/alice", "0", "GET", "/api/folders/class", None)[0])
            self.assertFalse(policy.listing_filter("alice", "/class/alice")("/class", False))


if __name__ == "__main__":
    unittest.main()

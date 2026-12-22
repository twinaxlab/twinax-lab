"""Audit CB-29, CB-30 (2026-12-04): a lab's data file holds device push passwords and its git remote: written 0600 in a
0700 folder; a remote with `user:token@` is never sent back whole (and the masked form sent back keeps it); creating a
GitHub repository uses the admin's connected account, so only an admin may."""
import json, os, stat, sys, tempfile, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


D = tempfile.mkdtemp()
core = types.ModuleType("core")
core.DATA, core.LABS, core.Fail, core.EXTRA_ROUTES, core.TICKS = D, D + "/labs-eve", Fail, {}, []
for n in ("eve", "need_lab", "lab_uuid", "lab_nodes", "lab_paths", "console_io"):
    setattr(core, n, lambda *a, **k: None)
def need_admin(user):
    if user.get("role") != "admin":
        raise Fail(403, "admins only")
core.need_admin = need_admin
with patch.dict(sys.modules, {"core": core, "conrecm": types.ModuleType("conrecm")}):
    import importlib.util
    spec = importlib.util.spec_from_file_location("auto_secrets_test", os.path.join(os.path.dirname(__file__), "..", "..", "auto.py"))
    auto = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(auto)
    except Exception as e:                       # the module's tail wires routes this stand-in core does not carry
        if not hasattr(auto, "git_remote_set"):
            raise


class Secrets(unittest.TestCase):
    def c(self, role="editor", **body):
        return types.SimpleNamespace(user={"tenant": 0, "role": role, "username": "u", "lab": "/x.yaml"}, cookie="", body=body)

    def setUp(self):
        self.path = os.path.join(auto.LABDIR, "L.json")
        p = patch.object(auto, "lab_file", lambda c: (self.path, "/x.yaml")); p.start(); self.addCleanup(p.stop)
        p = patch.object(auto, "public_key", lambda: "ssh-ed25519 AAA"); p.start(); self.addCleanup(p.stop)

    def test_the_share_list_is_for_admins_only(self):
        """Review ar20 item 1: every account's name and the lab it joined, to any signed-in account."""
        with self.assertRaises(Fail):
            auto.share_get(self.c())

    def test_the_lab_file_is_owner_only_in_an_owner_only_folder(self):
        auto.save(self.path, {"push": {"1": {"password": "s3cret"}}})
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(auto.LABDIR).st_mode), 0o700)

    def test_a_token_in_a_remote_is_never_sent_back_and_the_masked_form_keeps_it(self):
        url = "https://alice:ghp_TOKEN@github.com/alice/lab.git"
        got = auto.git_remote_set(self.c(url=url))
        self.assertEqual(got["url"], "https://***@github.com/alice/lab.git")
        self.assertNotIn("ghp_TOKEN", json.dumps(got))
        auto.git_remote_set(self.c(url=got["url"]))                     # the page saves the form it was shown
        self.assertEqual(auto.load(self.path)["git_remote"], url)        # the real one is kept
        auto.git_remote_set(self.c(url="git@github.com:alice/other.git"))
        self.assertEqual(auto.load(self.path)["git_remote"], "git@github.com:alice/other.git")
        with self.assertRaises(Fail):
            auto.git_remote_set(self.c(url="https://***@evil.example/x.git"))   # a masked form of nothing stored is refused

    def test_only_an_admin_creates_a_github_repository(self):
        with self.assertRaises(Fail) as e:
            auto.gh_create(self.c(role="editor"))
        self.assertEqual(e.exception.code, 403)


if __name__ == "__main__":
    unittest.main()

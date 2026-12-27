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
core.or_why = lambda fn: (fn(), "")
core._labids = {"at": 0}
core.lab_paths = lambda want=None: {"G": "/g.yaml", "S": "/s.yaml"}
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

    def test_a_data_file_that_cannot_be_read_is_never_written_over(self):
        """Final audit B-006: one byte lost, one setting changed, and the workbook, groups and logins were gone."""
        whole = json.dumps({"lab": "/x.yaml", "tasks": ["a"], "push": {"1": {"user": "u"}}})
        for text in (whole[:-1], "[1]", whole.replace("a", "\udcff", 1)):
            with open(self.path, "w", errors="surrogateescape") as f:
                f.write(text)
            before = open(self.path, "rb").read()
            d = auto.load(self.path)
            self.assertEqual(d.get("tasks", []), [])                       # a reader sees an empty one
            d["record"] = True
            with self.assertRaises(Fail) as e:
                auto.save(self.path, d)
            self.assertIn(self.path, e.exception.msg)
            self.assertEqual(open(self.path, "rb").read(), before)
        for text in ("", "\0" * 40):                                       # what a power cut leaves: nothing to keep, never stuck
            open(self.path, "w").write(text)
            auto.save(self.path, auto.load(self.path))
            self.assertEqual(json.load(open(self.path)), {})
        os.remove(self.path)
        self.assertNotIsInstance(auto.load(self.path), auto.Unread)        # a new lab has none yet

    def test_the_ticks_go_on_past_a_damaged_data_file(self):
        with open(self.path, "w") as f:
            f.write('{"schedule": [')
        auto.schedule_tick(); auto.git_auto_tick()
        self.assertEqual(open(self.path).read(), '{"schedule": [')


class AutomaticVersions(unittest.TestCase):
    def test_a_version_that_failed_is_tried_again_without_another_edit(self):
        """Final audit B-007: it was marked as saved, so an unchanged lab was never saved again."""
        path, lab = os.path.join(auto.LABDIR, "G.json"), core.LABS + "/g.yaml"
        os.makedirs(core.LABS, exist_ok=True)
        open(lab, "w").close()
        with open(path, "w") as f:
            json.dump({"lab": "/g.yaml", "git_auto": True}, f)
        self.addCleanup(lambda: (os.path.exists(path) and os.remove(path), os.remove(lab)))
        tried, now, fail = [], os.path.getmtime(lab) + 60, [True]

        def commit(*a, **k):
            tried.append(1)
            if fail[0]:
                raise Fail(500, "index.lock")
        with patch.object(auto, "commit_lab", commit), patch.object(auto.time, "time", lambda: now):
            auto.git_auto_tick()
            self.assertNotIn("git_mtime", json.load(open(path)))
            auto.git_auto_tick()
            self.assertEqual(len(tried), 1)                                    # not at every tick
            now, fail[0] = now + 301, False
            auto.git_auto_tick()
            auto.git_auto_tick()
        self.assertEqual((len(tried), json.load(open(path))["git_mtime"]), (2, os.path.getmtime(lab)))


class Schedule(unittest.TestCase):
    """Final audit B-01: a server that was off for days ran every missed day at once, a start and a stop side by side."""

    def test_a_lab_renamed_moved_or_in_the_trash_keeps_its_schedule(self):
        """Duet B-317: the data file held the lab's old path; at 08:00 nothing started and the schedule was erased."""
        path, ran, now = os.path.join(auto.LABDIR, "R.json"), [], 1_800_000_000
        daily = [{"id": "1", "group": "g", "action": "start", "at": now - 5, "repeat": "daily"}]
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        thread = lambda target, args, daemon: types.SimpleNamespace(start=lambda: ran.append(args[1]))
        def tick(where, seen=None):
            """The lab is at `where`; its list of labs says `seen` until it is read again."""
            for f in ("/new.yaml", "/Trash/new.yaml"):
                os.makedirs(os.path.dirname(core.LABS + f), exist_ok=True)
                os.path.exists(core.LABS + f) and os.remove(core.LABS + f)
            if where:
                open(core.LABS + where, "w").close()
            with open(path, "w") as f:
                json.dump({"lab": "/old.yaml", "tenant": 0, "groups": {"g": [1]}, "schedule": daily, "git_auto": True}, f)
            core._labids["at"] = 1
            find = lambda want=None: {"R": p} if (p := seen if seen and core._labids["at"] else where) else {}
            ran.clear()
            with patch.object(core, "lab_paths", find), patch.object(auto.time, "time", lambda: now), patch.object(auto.threading, "Thread", thread), \
                    patch.object(auto, "commit_lab", lambda i, lab, *a, **k: ran.append("git " + lab)), \
                    patch.object(os.path, "getmtime", lambda p: now - 60):
                auto.schedule_tick(); auto.git_auto_tick()
            return list(ran), len(json.load(open(path))["schedule"])
        self.assertEqual(tick("/new.yaml"), (["/new.yaml", "git /new.yaml"], 1))
        self.assertEqual(tick("/new.yaml", seen="/old.yaml"), (["/new.yaml", "git /new.yaml"], 1))     # the list was read before the move
        self.assertEqual(tick("/Trash/new.yaml"), ([], 1))                     # kept for when it is restored, nothing starts
        self.assertEqual(tick(None), ([], 0))                                  # gone for good

    def run_at(self, now, entries):
        path, ran = os.path.join(auto.LABDIR, "S.json"), []
        os.makedirs(core.LABS, exist_ok=True)
        open(core.LABS + "/s.yaml", "w").close()
        with open(path, "w") as f:
            json.dump({"lab": "/s.yaml", "tenant": 0, "groups": {"g": [1]}, "schedule": entries}, f)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        thread = lambda target, args, daemon: types.SimpleNamespace(start=lambda: ran.append(args[0]))
        with patch.object(auto.time, "time", lambda: now), patch.object(auto.threading, "Thread", thread):
            for _ in range(5):
                auto.schedule_tick()
        return ran, json.load(open(path))["schedule"]

    def test_days_off_run_nothing_and_the_next_day_is_on_the_clock(self):
        import time
        at = lambda d, h, m=0: time.mktime((2026, 3, d, h, m, 0, 0, 0, -1))
        daily = lambda a, d, h: {"id": a, "group": "g", "action": a, "at": int(at(d, h)), "repeat": "daily", "daily_at": f"{h:02d}:00"}
        ran, left = self.run_at(at(9, 10), [daily("stop", 6, 18), daily("start", 7, 8), {"id": "o", "group": "g", "action": "stop", "at": int(at(7, 9)), "repeat": None}])
        self.assertEqual((ran, {e["id"]: e["at"] for e in left}), ([], {"stop": int(at(9, 18)), "start": int(at(10, 8))}))
        ran, _ = self.run_at(at(9, 8) + 3, [daily("start", 9, 8)])
        self.assertEqual(ran, ["start"])
        ran, _ = self.run_at(at(9, 8, 5), [daily("start", 9, 8), {"id": "o", "group": "g", "action": "stop", "at": int(at(9, 8, 4)), "repeat": None}])
        self.assertEqual(ran, ["stop"])                                      # both a few minutes late: the later one is what was wanted

    def test_the_hour_stays_when_the_clocks_change(self):
        import time
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Paris"
        time.tzset()
        try:
            now = time.mktime((2026, 3, 28, 19, 0, 0, 0, 0, -1))              # the night the hour goes forward
            self.assertEqual(time.localtime(auto.next_daily("18:30", now))[2:5], (29, 18, 30))
        finally:
            os.environ.pop("TZ") if old is None else os.environ.update(TZ=old)
            time.tzset()


if __name__ == "__main__":
    unittest.main()

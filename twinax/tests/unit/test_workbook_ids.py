"""App audit fault 11: a workbook task gets an id that no other task has, and a file already saved with two of one id
is read with them told apart (the page keys its task list by id: a double froze it)."""
import json, os, sys, tempfile, types, unittest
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
core.version_of, core.same_version = lambda items: "v", lambda body, items: None
with patch.dict(sys.modules, {"core": core, "conrecm": types.ModuleType("conrecm")}):
    import importlib.util
    spec = importlib.util.spec_from_file_location("auto_workbook_test", os.path.join(os.path.dirname(__file__), "..", "..", "auto.py"))
    auto = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(auto)
    except Exception:                            # the module's tail wires routes this stand-in core does not carry
        if not hasattr(auto, "workbook_set"):
            raise


class WorkbookIds(unittest.TestCase):
    def c(self, **body):
        return types.SimpleNamespace(user={"tenant": 0, "role": "editor", "username": "u", "lab": "/x.yaml"}, cookie="", body=body)

    def setUp(self):
        self.path = os.path.join(auto.LABDIR, "W.json")
        if os.path.exists(self.path):
            os.remove(self.path)
        p = patch.object(auto, "lab_file", lambda c: (self.path, "/x.yaml")); p.start(); self.addCleanup(p.stop)

    def ids(self, wb):
        return [t["id"] for t in wb["tasks"]]

    def test_a_task_without_an_id_does_not_take_one_another_task_has(self):
        # two tasks saved, the first removed, one added: the page sends the old t2 and a task with no id
        got = auto.workbook_set(self.c(tasks=[{"id": "t2", "title": "B"}, {"title": "C"}]))
        self.assertEqual(len(set(self.ids(got))), 2, self.ids(got))
        self.assertEqual(self.ids(got)[0], "t2")                 # the task that had an id keeps it

    def test_two_tasks_sent_with_one_id_are_told_apart(self):
        got = auto.workbook_set(self.c(tasks=[{"id": "t1", "title": "A"}, {"id": "t1", "title": "B"}, {"title": "C"}]))
        self.assertEqual(len(set(self.ids(got))), 3, self.ids(got))
        self.assertEqual(self.ids(got)[0], "t1")

    def test_a_file_already_saved_with_two_of_one_id_is_read_with_distinct_ids(self):
        auto.save(self.path, {"workbook": {"tasks": [{"id": "t2", "title": "A", "text": "", "checks": []}, {"id": "t2", "title": "B", "text": "", "checks": []}]}})
        got = auto.workbook_get(self.c())
        self.assertEqual(len(set(self.ids(got))), 2, self.ids(got))
        self.assertEqual([t["title"] for t in got["tasks"]], ["A", "B"])
        again = auto.workbook_set(self.c(tasks=got["tasks"]))      # the page saves what it was shown: each double stays alone
        self.assertEqual(self.ids(again), self.ids(got))

    def test_a_file_missing_ids_or_holding_a_hostile_shape_still_opens(self):
        auto.save(self.path, {"workbook": {"tasks": [{"title": "A"}, {"id": None, "title": "B"}, "junk"]}})
        got = auto.workbook_get(self.c())
        self.assertEqual(len(set(self.ids(got))), 2)


if __name__ == "__main__":
    unittest.main()

import os, sys, tempfile, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.LABS = "/labs"
fake_core.EXTRA_ROUTES = {}


class FakeFail(Exception):
    def __init__(self, code, message):
        self.code, self.msg = code, message


def num(body, key, lo, hi):
    v = float(body.get(key) or 0)
    if not lo <= v <= hi:
        raise FakeFail(400, f"{key} must be between {lo} and {hi}")
    return v


fake_core.Fail = FakeFail
fake_core.num = num
fake_events = types.ModuleType("events")
fake_events.record = lambda *a, **k: None
with patch.dict(sys.modules, {"core": fake_core, "events": fake_events}):
    import impairments


class Impairments(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for p in (patch.object(impairments, "FILE", os.path.join(self.temp.name, "impairments.json")),
                  patch.object(fake_core, "live_link", self.find_link, create=True),        # find_link + the live check, either builder
                  patch.object(fake_core, "quality_devs", lambda dev, scope, user=None: [dev], create=True),
                  # the profiles go through the link verbs (step 6): core.link_quality is the one way in
                  patch.object(fake_core, "link_quality", lambda user, devs, q, seen=None: [self.calls.append((d, dict(q))) for d in devs], create=True),
                  patch.object(fake_core, "set_quality", lambda dev, q: self.fail("a profile set a tap directly, not through the link verbs"), create=True),
                  patch.object(impairments.events, "record", lambda *a, **k: self.events.append(a))):
            p.start()
            self.addCleanup(p.stop)
        self.calls, self.events = [], []

    def find_link(self, user, cookie, link):
        if link["iface"] == 9:
            raise FakeFail(404, "no such interface")
        return link["node"], link["iface"], f"vunl{link['node']}_{link['iface']}"

    def ctx(self, body, role="editor"):
        return types.SimpleNamespace(user={"username": "u", "role": role, "lab": "/a.yaml", "tenant": 1}, cookie="", q={}, body=body)

    def test_presets_immutable(self):
        for fn in (impairments.save, impairments.delete):
            with self.assertRaises(FakeFail) as e:
                fn(self.ctx({"name": "wi-fi", "delay_ms": 1}))
            self.assertEqual(e.exception.code, 409)
        names = [p["name"] for p in impairments.listing(self.ctx({}))["presets"]]
        self.assertEqual(len(names), 8)
        self.assertIn("Flaky (20% loss)", names)

    def test_save_delete_validation_and_roles(self):
        with self.assertRaises(FakeFail):
            impairments.save(self.ctx({"name": "x", "delay_ms": 1}, role="user"))
        for bad in ({"name": "../x"}, {"name": "x", "loss_pct": 101}, {"name": "x", "delay_ms": -1},
                    {"name": "x", "jitter_ms": 5}, {"name": "x", "rate_kbit": 10_000_001}):
            with self.assertRaises(FakeFail, msg=bad):
                impairments.save(self.ctx(bad))
        impairments.save(self.ctx({"name": "Mine", "description": "d", "delay_ms": 20, "jitter_ms": 2, "loss_pct": 0.5}))
        self.assertEqual([p["name"] for p in impairments.listing(self.ctx({}))["profiles"]], ["Mine"])
        with self.assertRaises(FakeFail):
            impairments.delete(self.ctx({"name": "Mine"}, role="user"))
        impairments.delete(self.ctx({"name": "Mine"}))
        self.assertEqual(impairments.listing(self.ctx({}))["profiles"], [])

    def test_apply_once_per_link_and_event(self):
        impairments.save(self.ctx({"name": "Mine", "delay_ms": 20, "loss_pct": 2}))
        r = impairments.apply(self.ctx({"profile": "Mine", "links": [{"node": 1, "iface": 0}, {"node": 2, "iface": 1},
                                                                       {"node": 1, "iface": 0}, {"node": 3, "iface": 9}]}, role="user"))
        self.assertEqual(r["applied"], ["1:0", "2:1"])
        self.assertEqual(r["failed"][0]["link"], "3:9")
        self.assertEqual([c[0] for c in self.calls], ["vunl1_0", "vunl2_1"])
        self.assertEqual(self.calls[0][1], {"delay_ms": 20, "jitter_ms": 0, "loss_pct": 2, "rate_kbit": 0, "duplicate_pct": 0, "reorder_pct": 0, "corrupt_pct": 0})
        self.assertEqual(len(self.events), 1)
        self.assertEqual(self.events[0][2], "experiment.impairment_apply")
        self.assertEqual(self.events[0][5]["profile"], "Mine")
        self.assertEqual(self.events[0][5]["links"], ["1:0", "2:1"])

    def test_apply_preset_and_clear(self):
        impairments.apply(self.ctx({"profile": "4G", "links": [{"node": 1, "iface": 0}]}))
        self.assertEqual(self.calls[0][1]["rate_kbit"], 20000)
        impairments.clear(self.ctx({"links": [{"node": 1, "iface": 0}]}))
        self.assertEqual(self.calls[1][1], {"delay_ms": 0, "jitter_ms": 0, "loss_pct": 0, "rate_kbit": 0, "duplicate_pct": 0, "reorder_pct": 0, "corrupt_pct": 0})
        self.assertEqual(self.events[-1][2], "experiment.impairment_clear")
        with self.assertRaises(FakeFail):
            impairments.apply(self.ctx({"profile": "nope", "links": [{"node": 1, "iface": 0}]}))
        with self.assertRaises(FakeFail):
            impairments.apply(self.ctx({"profile": "4G", "links": []}))
        self.assertEqual(len(self.calls), 2)


if __name__ == "__main__":
    unittest.main()

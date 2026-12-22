import os, sqlite3, sys, tempfile, types, unittest
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.need_lab = lambda user: user["lab"]
A, B = "0aaa0aaa-0000-4000-8000-00000000000a", "0bbb0bbb-0000-4000-8000-00000000000b"     # two labs (taps carry 8 hex digits)
fake_core.lab_uuid = lambda lab, cookie: A


class FakeFail(Exception):
    def __init__(self, code, message):
        self.code, self.msg = code, message


fake_core.Fail = FakeFail
with patch.dict(sys.modules, {"core": fake_core}), patch("threading.Thread.start"):
    import history


def parse_twinax_tap(name):                             # core.parse_twinax_tap (tested on the real core in test_engine_routes)
    import re
    m = re.fullmatch(r"nt(?:([0-9a-f]{8})([0-9a-f]{2})([0-9a-f]{2})|(\d+)_(\d+))", name)
    return None if not m else (m.group(1), int(m.group(2), 16), int(m.group(3), 16)) if m.group(1) else (None, int(m.group(4)), int(m.group(5)))


class History(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = os.path.join(self.temp.name, "history.sqlite")
        self.net = os.path.join(self.temp.name, "net")
        os.mkdir(self.net)

    def counters(self, name, rx, tx):
        directory = os.path.join(self.net, name, "statistics")
        os.makedirs(directory, exist_ok=True)
        for field, value in (("rx_bytes", rx), ("tx_bytes", tx)):
            with open(os.path.join(directory, field), "w") as f:
                f.write(str(value))

    def sample(self, ts, twinax=()):
        with patch.object(history.core, "running_rows", lambda strict=False: list(twinax), create=True), \
                patch.object(history.core, "parse_twinax_tap", parse_twinax_tap, create=True), \
                patch.object(history.core, "twinax_unit_here", lambda lab, node: True, create=True):
            history.sample_round(self.db, self.net, ts)

    def test_a_device_twinax_builder_runs_is_sampled_too(self):
        """fixes2 review, item 11: only EVE's devices had a history; one twinax's builder runs here or on a member has its own."""
        self.counters("nt0aaa0aaa0300", 50, 60)                              # step-6 name, this lab
        self.counters("nt3_1", 5, 6)                                         # the older name, this lab's device runs here
        self.counters("nt0bbb0bbb0300", 900, 900)                            # another lab's node 3
        twinax = [{"lab_id": "0aaa0aaa-x", "node": 3, "tenant": 2, "mem_mb": 70, "cpu_pct": 4.0, "builder": "twinax"},
                {"lab_id": "lab-c", "node": 9, "tenant": None, "mem_mb": 1, "cpu_pct": None, "builder": "twinax"}]
        self.sample(100, twinax)
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("SELECT tenant, lab_id, node, cpu_pct, mem_mb, rx_bytes, tx_bytes FROM history ORDER BY node").fetchall()
        self.assertEqual(rows, [("2", "0aaa0aaa-x", 3, 4.0, 70, 55, 66), ("", "lab-c", 9, None, 1, 0, 0)])

    def test_a_tap_going_away_mid_read_skips_that_tap_only(self):
        """agy 22 (seen live 12-09): reading a tap that was going away raised EINVAL, and the whole round was lost."""
        self.counters("nt0aaa0aaa0300", 50, 60)
        self.counters("nt3_1", 5, 6)
        real = open
        def flaky(p, *a, **k):
            if "nt3_1" in str(p) and str(p).endswith("tx_bytes"):
                raise OSError(22, "Invalid argument")
            return real(p, *a, **k)
        twinax = [{"lab_id": "0aaa0aaa-x", "node": 3, "tenant": 2, "mem_mb": 70, "cpu_pct": 4.0, "builder": "twinax"}]
        with patch("builtins.open", flaky):
            self.sample(100, twinax)
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("SELECT node, rx_bytes, tx_bytes FROM history").fetchall()
        self.assertEqual(rows, [(3, 50, 60)])                     # the other tap counted whole, the broken one not half

    def test_sample_sums_only_matching_taps_for_all_tenants(self):
        self.counters("nt0aaa0aaa0300", 100, 200)
        self.counters("nt0aaa0aaa030c", 30, 40)                               # port 12 of the same device
        self.counters("nt0aaa0aaa1e00", 900, 900)                             # node 30: not running
        self.counters("nt0bbb0bbb0100", 7, 9)
        twinax = [{"lab_id": A, "node": 3, "tenant": 2, "cpu_pct": 12.5, "mem_mb": 80, "builder": "twinax"},
                {"lab_id": B, "node": 1, "tenant": 4, "cpu_pct": None, "mem_mb": 24, "builder": "twinax"}]
        self.sample(100, twinax)
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("SELECT ts, tenant, lab_id, node, cpu_pct, mem_mb, rx_bytes, tx_bytes FROM history ORDER BY tenant").fetchall()
        self.assertEqual(rows, [(100, "2", A, 3, 12.5, 80, 130, 240),
                                (100, "4", B, 1, None, 24, 7, 9)])

    def test_rates_resets_and_lab_isolation(self):
        twinax = [{"lab_id": A, "node": 3, "tenant": 2, "cpu_pct": 12, "mem_mb": 80, "builder": "twinax"}]
        for ts, rx, tx in ((100, 100, 200), (110, 150, 300), (120, 10, 350)):
            self.counters("nt0aaa0aaa0300", rx, tx)
            self.sample(ts, twinax)
        points = history.read_points(self.db, A, 3, 0)
        self.assertEqual(points, [[100, 12, 80, 0, 0], [110, 12, 80, 40, 80], [120, 12, 80, 0, 40]])
        self.assertEqual(history.read_points(self.db, B, 3, 0), [])

    def test_downsample_keeps_ends_and_rates_use_consecutive_samples(self):
        twinax = [{"lab_id": A, "node": 3, "tenant": 2, "cpu_pct": 1, "mem_mb": 2, "builder": "twinax"}]
        for ts in range(500):
            self.counters("nt0aaa0aaa0300", ts * ts, ts)
            self.sample(ts, twinax)
        points = history.read_points(self.db, A, 3, 0)
        self.assertEqual(len(points), 240)
        self.assertEqual((points[0][0], points[-1][0]), (0, 499))
        self.assertEqual(points[-1][3], 8 * (499 ** 2 - 498 ** 2))

    def test_prune_removes_only_old_samples(self):
        twinax = [{"lab_id": A, "node": 3, "tenant": 2, "cpu_pct": 1, "mem_mb": 2, "builder": "twinax"}]
        self.sample(10, twinax)
        self.sample(20, twinax)
        with patch.object(history.core, "running_rows", lambda strict=False: [], create=True):
            history.sample_round(self.db, self.net, 20 + 7 * 86400, prune_before=20)
        self.assertEqual([p[0] for p in history.read_points(self.db, A, 3, 0)], [20])

    def test_route_validates_and_scopes_query_to_open_lab(self):
        self.sample(100, [{"lab_id": A, "node": 3, "tenant": 2, "cpu_pct": 1, "mem_mb": 2, "builder": "twinax"}])
        ctx = types.SimpleNamespace(user={"lab": "/x.yaml"}, cookie="", q={"node": "3", "minutes": "60"})
        with patch.object(history, "DB", self.db), patch.object(history.time, "time", return_value=100):
            self.assertEqual(history.r_history(ctx)["points"][0][:3], [100, 1, 2])
            for q in ({"node": "-1"}, {"node": "3", "minutes": "0"}, {"node": "3", "minutes": "bad"}):
                ctx.q = q
                with self.subTest(q=q), self.assertRaises(FakeFail):
                    history.r_history(ctx)


if __name__ == "__main__":
    unittest.main()

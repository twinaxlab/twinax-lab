"""Measured time-to-ready and RAM per type, image, machine and builder (measure.py)."""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import measure


class Figures(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "engine", "measure.json")
        self.m = measure.Store(self.path)

    def test_the_median_of_the_last_boots_kept_across_a_restart(self):
        for s in (10.0, 12.0, 50.0):
            self.m.add("viosl2", "viosl2-15.2", "hp", "twinax", ready_s=s)
        self.m.add("viosl2", "viosl2-15.2", "hp", "twinax", ram_mb=420)
        self.assertEqual(self.m.get("viosl2", machine="hp"), {"ready_s": 12.0, "worst_s": 50.0, "ram_mb": 420, "n": 3, "of": "machine"})
        again = measure.Store(self.path)
        self.assertEqual(again.get("viosl2", "viosl2-15.2", "hp", "twinax")["ready_s"], 12.0)
        for i in range(40):
            again.add("viosl2", "viosl2-15.2", "hp", "twinax", ready_s=11.0)
        self.assertEqual(again.get("viosl2", machine="hp"), {"ready_s": 11.0, "worst_s": 11.0, "ram_mb": 420, "n": measure.KEEP, "of": "machine"})   # the slow old boot left

    def test_a_machine_that_never_booted_the_type_gets_the_clusters_figure_and_an_unknown_type_none(self):
        self.m.add("iol", "l2.bin", "hp", "twinax", ready_s=6.0, ram_mb=180)
        self.m.add("iol", "l2.bin", "mac", "twinax", ready_s=8.0)
        self.assertEqual(self.m.get("iol", machine="oracle"), {"ready_s": 7.0, "worst_s": 8.0, "ram_mb": 180, "n": 2, "of": "cluster"})
        self.assertEqual(self.m.get("iol", machine="mac")["of"], "machine")
        self.assertIsNone(self.m.get("frr"))
        self.assertIsNone(self.m.get("iol", builder="eve"))
        self.m.add("iol", "l2.bin", "hp", "twinax")                                # nothing measured: nothing added
        self.m.add("iol", "l2.bin", "hp", "twinax", ready_s=True, ram_mb=-1)       # nonsense is never a figure
        self.assertEqual(self.m.get("iol", machine="hp")["n"], 1)
        self.assertEqual([r["machine"] for r in self.m.all()], ["hp", "mac"])

    def test_rows_of_the_first_format_are_not_read_and_are_kept_beside(self):
        """Engine step 5c: the rows written before late readiness was told apart hold VPCS times taken at the prompt that
        answered a key. They are never read again (order.py would start by them), and they are not thrown away either."""
        import json
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            json.dump({"vpcs\tvpcs\tmaster\teve": {"ready_s": [8.98, 12.4], "ram_mb": []}}, f)
        m = measure.Store(self.path)
        self.assertIsNone(m.get("vpcs"))
        m.add("vpcs", "vpcs", "master", "eve", ready_s=0.3)
        self.assertEqual(measure.Store(self.path).get("vpcs")["ready_s"], 0.3)
        with open(self.path + ".v1") as f:
            self.assertEqual(json.load(f)["vpcs\tvpcs\tmaster\teve"]["ready_s"], [8.98, 12.4])

    def test_the_rows_a_go_back_kept_aside_are_put_back_before_the_newer_code_writes(self):
        """Audit 49 and its reader: a Go back cut after its `stores.py down` and before the older code went in leaves the
        newer code on the format-1 file, the format-2 rows kept as `.v2`. A device ready before anything put them back wrote
        a fresh format 2 over the file, and `stores.py up` then left the 30 rows aside for good."""
        import json
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        rows = {f"vios\timg\tm{i}\t": {"ready_s": [60.0], "ram_mb": [512.0]} for i in range(30)}
        with open(self.path + ".v2", "w") as f:                                 # what the down kept
            json.dump({"v": 2, "rows": rows, "marks": ["a"]}, f)
        with open(self.path, "w") as f:                                         # format 1, written by that down
            json.dump(rows, f)
        measure.store(self.path).add("vpcs", "", "m1", "", ready_s=3.0, mark="b")      # the first ready of the newer service
        with open(self.path) as f:
            d = json.load(f)
        self.assertEqual((d["v"], len(d["rows"]), d["marks"]), (2, 31, ["a", "b"]))
        names = os.listdir(os.path.dirname(self.path))
        self.assertNotIn("measure.json.v2", names)
        self.assertEqual(len([n for n in names if n.startswith("measure.json.v1")]), 1)  # the format-1 file is kept, not read
        self.assertEqual(measure.Store(self.path).get("vios", machine="m3")["n"], 1)      # a second open finds nothing to move


    def test_one_store_per_file_concurrent_writers_lose_nothing_and_a_bad_file_is_kept(self):
        """Review of 5c, item 4: one Store object per call had a lock each and one temp name: rows were lost, a rename
        failed, or the file was left corrupt and the next load started from nothing."""
        import threading, json
        a, b = measure.store(self.path), measure.store(self.path)
        self.assertIs(a, b)
        ts = [threading.Thread(target=lambda i=i: [a.add("t%d" % i, "img", "hp", "twinax", ready_s=1.0 + j) for j in range(30)]) for i in range(8)]
        for t in ts: t.start()
        for t in ts: t.join()
        again = measure.Store(self.path)
        self.assertEqual(sorted(r["type"] for r in again.all()), ["t%d" % i for i in range(8)])
        self.assertEqual([f for f in os.listdir(os.path.dirname(self.path)) if f.startswith(".measure-")], [])
        with open(self.path, "w") as f:
            f.write('{"v": 2, "rows": {')                                       # cut short
        broken = measure.Store(self.path)
        self.assertIsNone(broken.get("t1"))
        self.assertTrue(os.path.exists(self.path + ".bad"))

    def test_the_worst_time_is_of_the_recent_boots_one_slow_boot_ages_out(self):
        """Review 2 of 5c, finding 3: the pass-over wait is twice the worst; one slow boot under a soak must not set it for good."""
        self.m.add("viosl2", "img", "hp", "eve", ready_s=120.0)
        self.assertEqual((self.m.get("viosl2")["worst_s"], self.m.worst()), (120.0, 120.0))
        for _ in range(measure.WORST_OF):
            self.m.add("viosl2", "img", "hp", "eve", ready_s=9.0)
        self.assertEqual((self.m.get("viosl2")["worst_s"], self.m.worst()), (9.0, 9.0))

    def test_the_same_ready_moment_said_again_adds_no_second_row(self):
        self.m.add("viosl2", "img", "hp", "eve", ready_s=9.0, mark=("L", 3, "boot", 2))
        self.m.add("viosl2", "img", "hp", "eve", ready_s=9.0, mark=("L", 3, "boot", 2))    # re-announced after a restart
        self.m.add("viosl2", "img", "hp", "eve", ready_s=9.4, mark=("L", 3, "boot", 3))
        self.assertEqual(measure.Store(self.path).get("viosl2")["n"], 2)
        self.assertEqual(measure.Store(self.path).worst(), 9.4)


if __name__ == "__main__":
    unittest.main()

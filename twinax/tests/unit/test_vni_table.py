"""Audit M-31 (2026-12-04): tunnel ids come from the master's persisted table, so two networks never share one (a bare
crc32 clashed at about 4 000 networks and joined two labs' traffic). The first choice is the old rule, so tunnels made
before the table keep their ids."""
import json, os, sys, tempfile, unittest, zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import clusterspec  # noqa: E402

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
first = lambda lab, net: 1 + zlib.crc32(f"{lab}:{net}".encode()) % clusterspec.VNI_SPACE


class VniTable(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "cluster", "vni.json")
        clusterspec.use_vni_table(self.path)

    def tearDown(self):
        clusterspec.use_vni_table(os.path.join(self.tmp.name, "gone", "vni.json"))
        clusterspec._vni["path"] = None
        self.tmp.cleanup()

    def test_the_first_choice_is_the_old_rule_and_it_is_kept(self):
        n = clusterspec.vni(LAB, 1)
        self.assertEqual(n, first(LAB, 1))
        self.assertEqual(json.load(open(self.path))["ids"], {f"{LAB}:1": n})
        clusterspec.use_vni_table(self.path)                 # a restart reads the same ids back
        self.assertEqual(clusterspec.vni(LAB, 1), n)

    def test_a_clash_takes_the_next_free_id(self):
        taken = first(LAB, 2)
        os.makedirs(os.path.dirname(self.path))
        json.dump({"ids": {"other-lab:7": taken}}, open(self.path, "w"))
        clusterspec.use_vni_table(self.path)
        got = clusterspec.vni(LAB, 2)
        self.assertNotEqual(got, taken)
        self.assertEqual(got, taken % clusterspec.VNI_SPACE + 1)
        self.assertEqual(clusterspec.vni("other-lab", 7), taken)       # the earlier network keeps its id
        clusterspec.use_vni_table(self.path)
        self.assertEqual(clusterspec.vni(LAB, 2), got)                 # and the moved one is the same after a restart

    def test_a_gone_lab_frees_its_ids(self):
        n = clusterspec.vni(LAB, 3)
        clusterspec.release_vnis(LAB)
        self.assertEqual(json.load(open(self.path))["ids"], {})
        self.assertEqual(clusterspec.vni(LAB, 3), n)                   # the same rule gives it again

    def test_an_unreadable_table_starts_empty_without_failing(self):
        os.makedirs(os.path.dirname(self.path))
        open(self.path, "w").write("{torn")
        open(self.path + ".bak", "w").write("")
        with self.assertLogs("twinax.cluster", "ERROR"):
            clusterspec.use_vni_table(self.path)
        self.assertEqual(clusterspec.vni(LAB, 1), first(LAB, 1))


if __name__ == "__main__":
    unittest.main()

"""Move to twinax from PNETLab (L7, 2026-12-05): EVE-shaped, with its own differences: the accounts live in `pnetlab_db`
(the pod is a column of users; roles with RAM/CPU/disk quotas in user_roles) and device disks sit in run folders named
by lab session and node session (tmp/<lab_session>/<node_session>), mapped back to their lab and node through
lab_sessions and node_sessions."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from movein import common

FIX = os.path.join(os.path.dirname(__file__), "..", "movein-fixtures", "pnetlab")
P1 = "5a6b7c8d-3333-4e5f-8a9b-0123456789ab"


class Pnetlab(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = common.scan(FIX)

    def test_detected_not_taken_for_eve(self):
        self.assertEqual(self.plan.platform, "pnetlab")

    def test_lab_keeps_its_own_attributes(self):
        lab = [i for i in self.plan.labs if i.kind == "lab"][0]
        self.assertEqual(lab.info["id"], P1)
        self.assertEqual(lab.info["extra_attrs"], {"sat": "-1"})
        self.assertEqual(len(self.plan.configs), 2)          # one inside the lab, one in the run folder

    def test_session_run_folders_map_to_lab_and_node(self):
        d = {i.path: i for i in self.plan.device_disks}
        r1 = d["/opt/unetlab/tmp/7/21/virtioa.qcow2"]
        self.assertEqual(r1.info["lab_session"], 7)
        self.assertEqual(r1.info["node_session"], 21)
        self.assertEqual((r1.info["lab_id"], r1.info["node"], r1.info["pod"]), (P1, 1, 3))
        self.assertEqual(r1.info["lab"], "/opt/unetlab/labs/admin/ospf.unl")
        self.assertEqual(r1.info["node_name"], "R1")
        self.assertEqual(r1.info["base_image"], "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2")
        self.assertEqual([s["name"] for s in r1.info["snapshots"]], ["lab-done"])
        orphan = d["/opt/unetlab/tmp/9/30/virtioa.qcow2"]       # no session row: carried anyway, and said
        self.assertIsNone(orphan.info.get("lab_id"))
        self.assertTrue(any("/opt/unetlab/tmp/9/30" in w for w in self.plan.warnings))

    def test_accounts_roles_pods_sessions(self):
        acc = {i.name: i for i in self.plan.accounts if i.kind == "account"}
        self.assertEqual(acc["admin"].info["pod"], 3)
        self.assertEqual(acc["admin"].info["role"], "admin")
        self.assertEqual(acc["admin"].info["hash_kind"], "sha256-unsalted")
        self.assertEqual(acc["stud"].info["role"], "student")
        self.assertFalse(acc["stud"].info["active"])
        self.assertEqual(acc["stud"].info["max_node"], 20)
        self.assertEqual(acc["stud"].info["workspace"], "/stud")
        roles = {i.name: i for i in self.plan.accounts if i.kind == "role"}
        self.assertEqual((roles["student"].info["ram"], roles["student"].info["cpu"], roles["student"].info["hdd"]), (8192, 4, 50))
        pods = {i.info["pod"]: i for i in self.plan.pods if i.kind == "pod"}
        self.assertEqual(pods[3].info["username"], "admin")
        self.assertEqual(pods[4].info["username"], "stud")
        sess = [i for i in self.plan.pods if i.kind == "lab-session"][0]
        self.assertEqual((sess.info["id"], sess.info["lab"], sess.info["pod"]), (7, "/admin/ospf.unl", 3))

    def test_store_module_is_platform_code(self):
        self.assertIn("/opt/unetlab/html/store", [s["path"] for s in self.plan.skipped])
        self.assertEqual(self.plan.unknown, [])

    def test_host_bridges(self):
        self.assertEqual({i.name for i in self.plan.hostnet if i.kind == "bridge"}, {"pnet0", "pnet1", "pnet9"})
        br = [i for i in self.plan.hostnet if i.name == "pnet0"][0]
        self.assertEqual(br.info["used_by"], [{"lab": "/opt/unetlab/labs/admin/ospf.unl", "network": 1}])


if __name__ == "__main__":
    unittest.main()

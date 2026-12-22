"""Review 2026-12-02: Undo of a deleted text or network brings it back under its own id (its cable style and later undo
steps name it); a taken id is refused, never reused for something else."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import unl

LAB = """<?xml version="1.0"?><lab name="x" id="y"><topology><nodes>
<node id="1" name="A" type="vpcs" ethernet="1" left="0" top="0"><interface id="0" name="eth0" type="ethernet" network_id="3"/></node>
</nodes><networks><network id="3" type="bridge" name="LAN" left="10" top="20" visibility="1"/></networks></topology>
<objects><textobjects><textobject id="2" name="t" type="text"><data>QQ==</data></textobject></textobjects></objects></lab>"""


class RestoreIds(unittest.TestCase):
    def setUp(self):
        self.t = unl.load(LAB)

    def test_network_and_its_port_come_back_with_the_same_id(self):
        unl.apply(self.t, {"op": "delete_network", "id": 3})
        out = unl.apply(self.t, {"op": "add_network", "id": 3, "type": "bridge", "name": "LAN", "left": 10, "top": 20, "visibility": 1})
        self.assertEqual(out["id"], 3)
        unl.apply(self.t, {"op": "attach", "node": 1, "iface": 0, "iface_name": "eth0", "network": 3})
        v = unl.view(self.t)
        self.assertEqual(v["networks"][3]["name"], "LAN")
        self.assertEqual(v["nodes"][1]["interfaces"][0]["network_id"], 3)

    def test_text_comes_back_with_the_same_id(self):
        unl.apply(self.t, {"op": "delete_text", "id": 2})
        self.assertEqual(unl.apply(self.t, {"op": "add_text", "id": 2, "name": "t", "type": "text", "data": "QQ=="})["id"], 2)

    def test_a_taken_id_is_refused(self):
        with self.assertRaises(unl.OpError) as e:
            unl.apply(self.t, {"op": "add_network", "id": 3, "name": "other"})
        self.assertEqual(e.exception.code, 409)
        with self.assertRaises(unl.OpError):
            unl.apply(self.t, {"op": "add_text", "id": 2, "data": ""})

    def test_without_an_id_the_next_is_taken_as_before(self):
        self.assertEqual(unl.apply(self.t, {"op": "add_network", "name": "N"})["id"], 4)


if __name__ == "__main__":
    unittest.main()

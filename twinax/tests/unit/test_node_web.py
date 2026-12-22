"""F22, F24: "Open web page" is offered for a device whose type declares a web interface, never for one that has none
(a VPCS once offered a web page that does not exist). The declaration is type data, never a list of today's devices."""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import devtypes, engineobj as eo
from test_engineobj import view, node, facts


class NodeWeb(unittest.TestCase):
    def test_declared_by_type_only(self):
        v = view([node(1, typ="vpcs", template="vpcs"), node(2)], {})
        f = facts(v)
        self.assertNotIn("web", eo.node_object(f, 1))
        self.assertNotIn("web", eo.node_object(f, 2))
        f["types"][2] = {**f["types"][2], "web": {"scheme": "https", "port": 443}}
        self.assertEqual(eo.node_object(f, 2)["web"], {"scheme": "https", "port": 443})

    def test_the_shape_allows_it(self):
        self.assertIn("web", eo.SHAPES["node"]["sometimes"])

    def test_every_declared_web_page_is_well_formed(self):
        """B8: the types that declare a page (devtypes/*.json) give a scheme and a port; plain routers, switches, VPCS
        and hosts declare none."""
        st = devtypes.Store(tempfile.mkdtemp())
        declared = {tid: st.get(tid)["web"] for tid in st.ids() if st.get(tid).get("web")}
        self.assertTrue(declared)
        for tid, w in declared.items():
            self.assertIn(w["scheme"], ("http", "https"), tid)
            self.assertTrue(0 < int(w["port"]) < 65536, tid)
        for tid in ("vios", "viosl2", "iol", "vpcs", "docker", "twinax-host"):
            self.assertNotIn(tid, declared)


if __name__ == "__main__":
    unittest.main()

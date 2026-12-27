"""B8 (F29, F32): the command line is "twinax" and reads TWINAX_URL / TWINAX_TOKEN; no host name of today's setup is
its default (F69)."""
import os, runpy, unittest
from unittest.mock import patch

CLI = os.path.join(os.path.dirname(__file__), "..", "..", "cli", "twinax")


def load(env):
    with patch.dict(os.environ, env, clear=True):
        return runpy.run_path(CLI, run_name="cli_under_test")


class CliNames(unittest.TestCase):
    def test_new_names(self):
        g = load({"TWINAX_URL": "http://lab.example/", "TWINAX_TOKEN": "t1"})
        self.assertEqual((g["URL"], g["TOKEN"]), ("http://lab.example", "t1"))

    def test_no_host_default(self):
        self.assertEqual(load({})["URL"], "http://localhost")
        src = open(CLI, encoding="utf-8").read()
        self.assertNotIn("server-1", src)
        self.assertIn('prog="twinax"', src)

    def test_a_lab_with_a_space_in_its_name(self):
        """Final audit B-23: http.client refuses a space, so no command worked on such a lab."""
        g, asked = load({"TWINAX_TOKEN": "t1"}), []
        g["eve"].__globals__["ask"] = lambda method, path, body=None: asked.append(path)
        g["eve"]("GET", "/labs/My lab.yaml/nodes?a=1&b=2%20x")
        self.assertEqual(asked, ["/api/twinax/eve/labs/My%20lab.yaml/nodes?a=1&b=2%20x"])


if __name__ == "__main__":
    unittest.main()

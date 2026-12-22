"""Audit M-36 / L-12 (2026-12-04): the walk of the lab files (core.lab_paths) never loses a lab. Its three triggers: a file
EVE-NG is rewriting in place (no id readable this time), an id after the first 600 bytes, an upper-case id."""
import os, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
with patch("os.makedirs"):                      # core makes its folders under /opt at import
    import core

A = "9858adcd-4628-4df5-a179-9106e3c27500"
B = "ABCDEF01-4628-4DF5-A179-9106E3C27500"


class LabIds(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp() + "/"
        p = patch.object(core, "LABS", self.d); p.start(); self.addCleanup(p.stop)
        core._labids.update(at=0, map={})

    def write(self, name, text):
        open(os.path.join(self.d, name), "w").write(text)
        core._labids["at"] = 0

    def test_an_id_after_600_bytes_and_an_upper_case_id_are_read(self):
        self.write("a.yaml", '<?xml version="1.0"?>\n<lab name="a" ' + 'x="' + "y" * 900 + f'" id="{A}" version="1">\n</lab>')
        self.write("b.yaml", f'<?xml version="1.0"?>\n<lab name="b" id="{B}">\n</lab>')
        self.assertEqual(core.lab_paths(), {A: "a.yaml", B: "b.yaml"})

    def test_a_file_being_rewritten_keeps_the_id_it_had(self):
        self.write("a.yaml", f'<lab name="a" id="{A}"></lab>')
        self.assertEqual(core.lab_paths(), {A: "a.yaml"})
        self.write("a.yaml", "")                                     # EVE-NG truncated it and has not written it yet
        self.assertEqual(core.lab_paths(), {A: "a.yaml"})
        os.remove(os.path.join(self.d, "a.yaml"))                    # a removed file is gone (the master's grace takes over)
        core._labids["at"] = 0
        self.assertEqual(core.lab_paths(), {})


if __name__ == "__main__":
    unittest.main()

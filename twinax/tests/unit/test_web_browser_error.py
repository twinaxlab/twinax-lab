"""F25: when the in-lab browser cannot start, the answer is a sentence; the container runtime's output goes to the log only."""
import os, subprocess, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
SRC = open(os.path.join(HERE, "..", "..", "web.py")).read()


class BrowserError(unittest.TestCase):
    def test_no_process_output_in_the_answer(self):
        i = SRC.index("could not be started")
        line = SRC[SRC.rindex("\n", 0, i):SRC.index("\n", i)]
        self.assertNotIn("stderr", line, "the runtime's output must not reach the browser")
        self.assertIn("logging.getLogger", SRC[i - 400:i], "the output must still be logged")


if __name__ == "__main__":
    unittest.main()

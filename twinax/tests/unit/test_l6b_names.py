"""The names a text console was saved under are one console (audit 12-08, M67)."""
import os, sys, unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import clusterspec, display


class TextConsoleNames(unittest.TestCase):
    def test_every_saved_name_of_a_text_console_is_telnet(self):
        for name in (None, "", "telnet", "html5_telnet", "HTML5_Telnet"):
            self.assertEqual(display.canon(name), "telnet", name)
            self.assertEqual(clusterspec._console(name), "telnet", name)
            self.assertIsNone(display.kind(name))
        for name in ("vnc", "html5_vnc", "rdp", "spice", "serial-over-carrier-pigeon"):
            self.assertEqual(display.canon(name), name)                 # a screen, or a name nobody knows: as it is
            self.assertEqual(clusterspec._console(name), name)

    def test_the_server_and_the_agent_use_the_one_rule(self):
        for path, word in (("live.py", 'node.get("console") or "telnet"'), ("clusterspec.py", '"console": str(node.get("console")'),
                           (os.path.join("agent", "launcher.py"), 'e.get("console", "telnet") != "telnet"')):
            with open(os.path.join(HERE, "..", "..", path), encoding="utf-8") as f:
                self.assertNotIn(word, f.read(), path)                  # no place compares the saved name by itself

"""B8/B6 audit item 3: the installer removed /opt/twinax/www/app/devices_icons and gns3 with rm -rf. Those pictures and
the chat module were removed by name in the releases of 12-02 to Part 8 step 3; /opt/twinax never had them (Part 8
step 4, checked on server-1: none left), so that step went. The folders are still never removed recursively."""
import os, unittest

SRC = open(os.path.join(os.path.dirname(__file__), "..", "..", "install.sh")).read()


class OnlyShippedFilesGo(unittest.TestCase):
    def test_no_recursive_removal_of_those_folders(self):
        self.assertNotRegex(SRC, r"rm -rf[^\n]*(devices_icons|/gns3)")


if __name__ == "__main__":
    unittest.main()

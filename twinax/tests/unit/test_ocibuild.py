"""A shipped recipe built without a container engine (ocibuild.py, audit 12-08, M6): the four words read, anything else
refused with its line, and every shipped recipe is one twinax can build. The build itself is proven live (a root build
of the three service images and their start to "ready"; see the merged audit list, M6)."""
import glob, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import ocibuild


class Recipe(unittest.TestCase):
    def test_the_four_words_and_continued_lines(self):
        text = "# a note\nFROM alpine:3.20@sha256:" + "d9" * 32 + "\nRUN apk add a \\\n b\nCOPY start.sh /usr/local/bin/x\nCMD [\"/bin/sh\"]\n"
        self.assertEqual(ocibuild.parse(text), [("FROM", "alpine:3.20@sha256:" + "d9" * 32), ("RUN", "apk add a b"),
                                                ("COPY", "start.sh /usr/local/bin/x"), ("CMD", '["/bin/sh"]')])

    def test_anything_else_is_said_with_its_line(self):
        for text, says in (("FROM a\nADD x /y\n", "ADD x /y"), ("RUN x\n", "starts with one FROM"), ("FROM a\nFROM b\n", "one FROM"),
                           ("FROM a\nRUN x \\\n", "backslash"), ("", "one FROM"), ("FROM a\nRUN\n", "RUN")):
            with self.assertRaises(ocibuild.BuildError) as e:
                ocibuild.parse(text)
            self.assertIn(says, str(e.exception), text)

    def test_every_shipped_recipe_is_one_twinax_builds(self):
        recipes = glob.glob(os.path.join(HERE, "..", "..", "devtypes", "recipes", "*", "Dockerfile"))
        self.assertTrue(recipes)
        for p in recipes:
            with open(p) as f:
                steps = ocibuild.parse(f.read())
            self.assertRegex(steps[0][1], r"@sha256:[0-9a-f]{64}$", p)                   # pinned: the same base every time
            for word, arg in steps:
                if word == "COPY":
                    self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(p), arg.split()[0])), p)

    def test_build_steps_may_change_owners_as_an_engines_build_does(self):
        for cap in ("CAP_CHOWN", "CAP_FOWNER", "CAP_DAC_OVERRIDE", "CAP_SETUID", "CAP_SETGID"):
            self.assertIn(cap, ocibuild.CAPS)


if __name__ == "__main__":
    unittest.main()

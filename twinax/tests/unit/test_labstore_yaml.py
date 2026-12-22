"""The YAML subset twinax's lab files use (twinax/labyaml/yamlsub.py): what it writes reads back exactly, both with
its own reader and with PyYAML when that is installed (so other tools see the same values), and what is outside the
subset is refused, never guessed."""
import os, sys, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from labyaml.yamlsub import loads, dumps, Flow, YamlError  # noqa: E402

try:
    import yaml as pyyaml
except ImportError:                                           # optional cross-check only, never needed by twinax
    pyyaml = None

STRINGS = ["a", "a\n", "a\n\n", "\n", "\n\n", "", "  x\ny", "\nfoo\n", "a\n  \n", "x\ty\n\tz", "t\r\nx\r\n", "a: b",
           "#x", "-1", "-0", "007", "1.5", "true", "Y", "No", "null", "~", "\u00e9 \u00fc \u6f22\n\u65e5\u672c",
           "\x7f\x85\u2028x", "  ", "a ", '"q"\n', "line1\n\n\nline4\n\n", "x # y", "{a}", "[1]", "- a", "a,b",
           "\ufeffbom", "tab\tin", "\x00\x01", "\U0001F600 smile", "back\\slash", "it's", "\u00a0nbsp", "a\u2029b",
           "end\\", "| not a block", "> nor this", "&anchor", "*alias", "!tag", "%x", "@x", "`x", "?x", ":x",
           "key:", "1_000", "0x1F", "1e3", ".inf", "<<", "=", "a\n#not comment\n  b\n", " lead\n", "\n\nx"]


def norm(v):
    """Integers read back from strings we wrote bare: compare them as the text."""
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items()}
    if isinstance(v, list):
        return [norm(x) for x in v]
    return str(v) if isinstance(v, int) and not isinstance(v, bool) else v


class YamlSubset(unittest.TestCase):
    def doc(self, s):
        return {"k": s, "l": [{"a": s, "b": Flow(x=s, y="z")}, s], "m": {"n": {"o": s}}, "f": Flow({s: s})}

    def test_strings_read_back_exactly(self):
        for s in STRINGS:
            d = self.doc(s)
            text = dumps(d)
            self.assertEqual(norm(loads(text)), d, f"{s!r}:\n{text}")

    @unittest.skipIf(pyyaml is None, "PyYAML not installed")
    def test_pyyaml_reads_the_same(self):
        for s in STRINGS:
            d = self.doc(s)
            text = dumps(d)
            self.assertEqual(norm(pyyaml.safe_load(text)), d, f"{s!r}:\n{text}")

    def test_types(self):
        d = {"i": 1, "neg": -5, "t": True, "f": False, "n": None, "e": {}, "el": [], "s": "x", "big": 10 ** 30,
             "lst": [1, "a", None]}
        self.assertEqual(loads(dumps(d)), d)

    def test_hand_written(self):
        text = ("# a lab\n---\nname: 'it''s'  # comment\nlist:\n- a\n-   b\n- {x: 1, 'y': \"two\", z: }\nnested:\n"
                "  - key: v\n    other: |+\n      kept\n\n  - [1, 2, \"three\"]\nblock: |-\n    no newline\n"
                "float: 1.50\nyes_is_text: yes\n")
        self.assertEqual(loads(text), {"name": "it's", "list": ["a", "b", {"x": 1, "y": "two", "z": None}],
                                       "nested": [{"key": "v", "other": "kept\n\n"}, [1, 2, "three"]],
                                       "block": "no newline", "float": "1.50", "yes_is_text": "yes"})

    def test_refused(self):
        for bad in ("a: &x 1\n", "a: *x\n", "a: !!str 1\n", "a: >\n  folded\n", "a: 1\nb: 2\na: 3\n",
                    "a: \"open\n", "a: x # ends it\n  y\n", "a: x\n  b: y\n", "a: x\n# note\n  y\n",
                    "a: 1\n...\nb: 2\n", "a:\n\t- 1\n", "a: {b: {c: 1}}\n", "  a: 1\n",
                    "a: 1\n b: 2\n", "a: \"x\" junk\n", "a: \"\\q\"\n"):
            with self.assertRaises(YamlError, msg=repr(bad)):
                loads(bad)

    def test_long_lines_read_in_linear_time(self):
        """L2i: a 1 MB line (a hostile or broken file) is read or refused in well under a second: no pattern on the
        reader's path tries every split of a run of spaces."""
        sp = " " * 1_000_000
        for text in ("a" + sp + "x\n", "a" + sp + ": 1\n", "a" + sp + ":x\n", "-a" + sp + ": 1\n", "- a" + sp + "x\n",
                     "k: {a" + sp + "b}\n", "k: {a" + sp + ": b" + sp + "}\n", "k: {a: b" + sp + "c\n",
                     "k: [a" + sp + "b\n", "k: [a" + sp + "b]\n", "k: [a,  " + sp + '"b]\n', "k: a" + sp + "!\n"):
            t = time.perf_counter()
            try:
                loads(text)
            except YamlError:
                pass
            self.assertLess(time.perf_counter() - t, 1.0, repr(text[:6]))

    def test_a_quote_never_closed_is_refused_in_linear_time(self):
        """Re-audit 12-14, D-N3: each following line had the whole text matched again (8,000 lines: 6.5 s)."""
        for q in "\"'":
            t = time.perf_counter()
            with self.assertRaises(YamlError):
                loads(f"name: {q}x\n" + "  abcdefgh\n" * 8000)
            self.assertLess(time.perf_counter() - t, 1.0, q)
            t = time.perf_counter()
            self.assertEqual(loads(f"name: {q}x\n" + "  y\n" * 8000 + f"  z{q}\n"), {"name": "x" + " y" * 8000 + " z"})
            self.assertLess(time.perf_counter() - t, 1.0, q)

    def test_quoted_text_over_lines_reads_as_yaml_does(self):
        for text, want in (('a: "x\\\n\n  y"\n', "x\ny"), ('a: "x \\" y\n  z \\\\\n  end"\n', 'x " y z \\ end'), ("a: 'it''s\n  ''q'' end'\n", "it's 'q' end"),
                           ("a: 'x\n\n\n  y'  # note\n", "x\n\ny"), ('a: "x\n  "\n', "x ")):
            self.assertEqual(loads(text), {"a": want}, text)
            if pyyaml:
                self.assertEqual(pyyaml.safe_load(text), {"a": want}, text)

    def test_digits(self):
        """L2i: text of more than 18 digits is written quoted (str(int()) has a length limit); a bare whole number past
        the reader's cap is refused with its line, never a crash."""
        for s in ("9" * 18, "-" + "9" * 17, "9" * 19, "-" + "9" * 18, "1" * 5000):
            text = dumps({"k": s})
            self.assertEqual(norm(loads(text)), {"k": s})
            self.assertEqual(text.startswith('k: "'), len(s) > 18, s[:20])
        for bad in ("k: " + "1" * 5000 + "\n", "a: 1\nk: [" + "1" * 5000 + "]\n", "k: {a: -" + "1" * 5000 + "}\n"):
            with self.assertRaises(YamlError) as e:
                loads(bad)
            self.assertIn("line", str(e.exception))

    def test_eve_ng_templates_fold_long_values_and_end_with_dots(self):
        """Audit 12-13, D1-03: every EVE-NG template ends with `...` and many fold their options over several lines;
        a master (no PyYAML) refused them all, in the move-in and in Images > Templates > Import. Read as PyYAML reads them."""
        text = ("# Copyright\n---\ntype: qemu\nname: R\nqemu_options: -machine type=pc,accel=kvm\n  -serial mon:stdio\n"
                "\n  -nographic\ncpu: 1\ndescription: \"Cisco\n  router\"\nnote: 'it''s\n  long'\n"
                "esc: \"a\\\n  b\"\nn: 1\n  2\n...\n# after the end\n")
        want = {"type": "qemu", "name": "R", "qemu_options": "-machine type=pc,accel=kvm -serial mon:stdio\n-nographic",
                "cpu": 1, "description": "Cisco router", "note": "it's long", "esc": "ab", "n": "1 2"}
        self.assertEqual(loads(text), want)
        if pyyaml:
            self.assertEqual(pyyaml.safe_load(text), want)

    def test_a_long_folded_value_is_read_once_not_copied_for_each_line(self):
        """Audit 46: every line of unquoted text over many lines copied the whole text so far and read it again (1.2 MB: 8 s)."""
        from unittest import mock
        from labyaml import yamlsub
        n, seen = 3000, []
        real = yamlsub._plain
        text = "k: a\n" + " b\n" * n + "\n c\nm: 7\n  8 # end\nz: 5\n"
        with mock.patch.object(yamlsub, "_plain", lambda s: seen.append(len(s)) or real(s)):
            got = loads(text)
        self.assertEqual(got, {"k": "a" + " b" * n + "\nc", "m": "7 8", "z": 5})
        self.assertLess(len(seen), 10)                       # not one read of the growing text for each of the 3000 lines

    def test_empty(self):
        self.assertIsNone(loads(""))
        self.assertIsNone(loads("# only a comment\n"))


if __name__ == "__main__":
    unittest.main()

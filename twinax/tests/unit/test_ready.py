"""Readiness from the console text (agent/ready.py). The native recorder's ready.rs is held to the same cases: CASES below
is also what its own tests check (native/console/src/ready.rs, `cargo test ready`)."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "agent"))
import ready

# (pattern, the chunks as they arrive, the index of the chunk that must report ready or None)
CASES = [
    ("Press RETURN to get started", [b"booting\r\n", b"Press RETURN to get started!\r\n", b"more"], 1),
    ("Press RETURN to get started", [b"Press RET", b"URN to get ", b"started"], 2),                              # split over three reads
    ("Press RETURN to get started", [b"Press \x1b[1mRETURN\x1b[0m to get started"], 0),                          # painted
    ("Press RETURN to get started", [b"Press RETURN \x1b[", b"1;32mto get started"], 1),                         # a control sequence cut in half
    ("Press RETURN to get started", [b"\x1b]0;window title Press RETURN to get started\x07", b"nothing yet"], None),   # a title is not console text
    (r"VPCS> ?$", [b"Welcome\r\n", b"\r\nVPCS> "], 1),                                                           # a prompt as the last line
    (r"VPCS> ?$", [b"VPCS> show\r\n"], None),                                                                    # not at the end of a line
    (r"^login: $", [b"Ubuntu 22.04\r\n\r\nhost login: "], None),
    (r"^\S+ login: $", [b"Ubuntu 22.04\r\n\r\nhost login: "], 0),
    (r"Switch>", [b"x" * 5000, b"Swi", b"tch>"], 2),                                                            # long output before it
    (r"ready", [b"ready", b"ready"], 0),                                                                         # once per boot
    (r"Press RETURN to get started|initial configuration dialog\? \[yes/no\]",                                    # IOS with no config stops here
     [b"Would you like to enter the initial configuration dia", b"log? [yes/no]: ", b"no\r\nPress RETURN to get started!"], 1),
]


class Match(unittest.TestCase):
    def test_the_shared_cases(self):
        for pattern, chunks, want in CASES:
            m = ready.Matcher(pattern)
            got = [i for i, c in enumerate(chunks) if m.feed(c)]
            self.assertEqual(got, [] if want is None else [want], (pattern, chunks))

    def test_only_the_last_text_is_kept_between_reads(self):
        m = ready.Matcher("never")
        for _ in range(100):
            m.feed(b"a" * 10000)
        self.assertEqual(len(m.tail), ready.TAIL)

    def test_a_bad_pattern_is_refused_with_a_sentence(self):
        for bad in ("(", "", "x" * 600, None, "a{99999999999999999999}"):
            with self.assertRaises(ValueError) as e:
                ready.Matcher(bad)
            self.assertIn("readiness pattern", str(e.exception))

    def test_cleaning_is_the_same_however_the_bytes_are_cut(self):
        raw = b"a\x1b[31mb\x1b]2;t\x1b\\c\r\nd\x1bMe\x1b[?25l"
        whole = ready.Cleaner().feed(raw)
        self.assertEqual(whole, b"abc\nde")
        for cut in range(len(raw) + 1):
            c = ready.Cleaner()
            self.assertEqual(c.feed(raw[:cut]) + c.feed(raw[cut:]), whole, cut)


if __name__ == "__main__":
    unittest.main()

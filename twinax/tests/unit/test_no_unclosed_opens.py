"""A ratchet on resources left to the garbage collector (12-04: `with sqlite3.connect()` kept every cluster-store connection
open, and the unit suite ran out of descriptors under a 1024-file limit). Product code never opens SQLite that way, and the
count of `open(...)` used without a `with` may only go down: each one converted lowers MAX_OPEN_WITHOUT_WITH."""
import os, re, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
MAX_OPEN_WITHOUT_WITH = 61           # 12-04 after the first sweep (120 before); lower it with every file cleaned, never raise it
PATTERN = re.compile(r"open\([^()]*(\([^()]*\))?[^()]*\)\.(read|readline|readlines|write)\(|json\.load\(open\(|"
                     r"json\.dump\([^;]*,\s*open\(|for [a-z_]+ in open\(")


def product_files():
    for d in (ROOT, os.path.join(ROOT, "agent")):
        for f in sorted(os.listdir(d)):
            if f.endswith(".py"):
                yield os.path.join(d, f)


class NoUnclosed(unittest.TestCase):
    def test_sqlite_is_never_opened_with_a_bare_with(self):
        bad = [f"{os.path.relpath(p, ROOT)}:{i}" for p in product_files()
               for i, l in enumerate(open(p, encoding="utf-8"), 1) if re.search(r"with\s+sqlite3\.connect\(", l)]
        self.assertEqual(bad, [], "`with sqlite3.connect()` commits but never closes: use a closing context")

    def test_opens_without_with_never_grow(self):
        hits = []
        for p in product_files():
            with open(p, encoding="utf-8") as f:
                hits += [f"{os.path.relpath(p, ROOT)}:{i}" for i, l in enumerate(f, 1) if PATTERN.search(l)]
        self.assertLessEqual(len(hits), MAX_OPEN_WITHOUT_WITH, "new open() without a with:\n" + "\n".join(hits))


if __name__ == "__main__":
    unittest.main()

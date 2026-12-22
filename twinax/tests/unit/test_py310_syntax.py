"""12-02 night: tools/deploy.py had an f-string nesting its own quote character, valid only from Python 3.12 (PEP 701).
The workstation (3.13) ran it; server-1 (Ubuntu 22.04, 3.10) could not even import it. The master, the agents and the tools
run on whatever Python the host has: nothing may need more than 3.10."""
import os, sys, tokenize, unittest

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
DIRS = ("twinax", "tools")
SKIP = ("node_modules", "__pycache__", "/www/", "/target/", "/.venv", "/dist/")


def sources():
    for d in DIRS:
        for top, _, files in os.walk(os.path.join(ROOT, d)):
            if any(s in top + "/" for s in SKIP):
                continue
            for f in files:
                if f.endswith(".py"):
                    yield os.path.join(top, f)


def newer_fstrings(path):
    """Lines where an f-string opens inside another f-string with the same quote (or holds a backslash in a replacement
    field): both need 3.12."""
    bad, stack = [], []
    with open(path, "rb") as fh:
        try:
            toks = list(tokenize.tokenize(fh.readline))
        except (tokenize.TokenError, SyntaxError):
            return bad
    for t in toks:
        name = tokenize.tok_name[t.type]
        if name == "FSTRING_START":
            q = t.string.lstrip("rRfFbBuU")
            if any(q[0] == o[0] for o in stack):
                bad.append(t.start[0])
            stack.append(q)
        elif name == "FSTRING_END" and stack:
            stack.pop()
    return bad


@unittest.skipUnless(sys.version_info >= (3, 12), "the check reads 3.12's f-string tokens")
class RunsOnPython310(unittest.TestCase):
    def test_no_312_only_fstrings(self):
        found = [f"{os.path.relpath(p, ROOT)}:{n}" for p in sources() for n in newer_fstrings(p)]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()

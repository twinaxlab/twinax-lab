"""No server message a user can see names EVE (user 2026-12-01: every mention of EVE out of the app; the product is
"twinax lab"). Read with ast, whole statements (review 12-02 round 2: one line at a time missed a sentence split over three
lines): the strings of every raised error and Fail(...), of the "message"/"why"/"error"/"reason" fields set in a dict or by
assignment, and the sentences returned by the functions in SENTENCES. In the server and the agent; log lines and the PHP
patches are not shown. Docstrings are not messages."""
import ast, glob, os, re, unittest

HERE = os.path.join(os.path.dirname(__file__), "..", "..")
EVE = re.compile(r"\bEVE\b|EVE[-+ ]?NG|EVE\+")
KEYS = {"message", "why", "error", "reason"}
SENTENCES = {"live.py": {"twinax_only"}, "agent/linkend.py": {"why_not_pulled"}, "agent/launcher.py": {"vpcs_why"}}


def files():
    yield from sorted(glob.glob(os.path.join(HERE, "*.py")) + glob.glob(os.path.join(HERE, "agent", "*.py")))


def strings(node):
    return [c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)]


def shown(tree, returns_of=()):
    """(line, text) of every string a user can be shown, per the rules above."""
    docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.Module, ast.AsyncFunctionDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    out = []
    for n in ast.walk(tree):
        parts = []
        if isinstance(n, ast.Raise) and n.exc is not None:
            parts = [n.exc]
        elif isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "Fail":
            parts = n.args
        elif isinstance(n, ast.Dict):
            parts = [v for k, v in zip(n.keys, n.values) if isinstance(k, ast.Constant) and k.value in KEYS]
        elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                                                and t.slice.value in KEYS for t in n.targets):
            parts = [n.value]
        elif isinstance(n, ast.FunctionDef) and n.name in returns_of:
            parts = [r.value for r in ast.walk(n) if isinstance(r, ast.Return) and r.value is not None]
            parts += [a.value for a in ast.walk(n) if isinstance(a, ast.Assign)]
        for p in parts:
            for c in ast.walk(p):
                if isinstance(c, ast.Constant) and isinstance(c.value, str) and id(c) not in docs and EVE.search(c.value):
                    out.append((c.lineno, c.value))
    return out


class NoEveInMessages(unittest.TestCase):
    def test_messages_do_not_name_eve(self):
        bad = []
        for f in files():
            name = os.path.relpath(f, HERE)
            with open(f, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for line, text in sorted(set(shown(tree, SENTENCES.get(name, ())))):
                bad.append(f"{name}:{line}: {text.strip()[:110]}")
        self.assertEqual(bad, [], "\n".join(bad))

    def test_the_check_sees_a_sentence_split_over_lines(self):
        src = 'def f():\n    raise ValueError(\n        "the start failed "\n        "in EVE")\n'
        self.assertEqual(len(shown(ast.parse(src))), 1)
        self.assertEqual(shown(ast.parse('def f():\n    """EVE docs."""\n    return 1\n')), [])


if __name__ == "__main__":
    unittest.main()

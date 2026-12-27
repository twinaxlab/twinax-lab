"""Final audit, own check: install.sh's removal called agent/host._save after the function had gone, so the web ports stayed
open in the host's firewall. Python inside a shell script is read here too: each name it takes from twinax's code is there."""
import ast, os, re, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
SCRIPT = re.compile(r"(\.(sh|spec)|/(pre|post)(inst|rm))$")


def scripts():
    for top in ("twinax", "tools"):
        for d, ds, fs in os.walk(os.path.join(ROOT, top)):
            ds[:] = [x for x in ds if x not in ("node_modules", "target", "app", "__pycache__")]
            yield from (p for p in (os.path.join(d, f) for f in fs) if SCRIPT.search(p))


def pieces(text):
    """The Python in a shell script: its here-documents and its `-c` words (what is no Python is passed over)."""
    for m in re.finditer(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n(.*?)\n\1\b", text, re.S):
        yield m[2]
    for m in re.finditer(r"-c '([^']*)'|-c \"((?:[^\"\\]|\\.)*)\"", text):
        yield (m[1] or m[2] or "").strip()


def missing(piece):
    """[module.name] a piece takes from a module of twinax that has no such name."""
    try:
        tree = ast.parse(piece)
    except SyntaxError:
        return []
    out = []
    names = {a.asname or a.name: a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and isinstance(n.ctx, ast.Load) and n.value.id in names:
            mod = names[n.value.id]
            for d in ("twinax", "twinax/agent"):
                p = os.path.join(ROOT, d, mod + ".py")
                if os.path.exists(p):
                    with open(p, encoding="utf-8") as f:
                        if not re.search(rf"^(?:def|class) {n.attr}\b|^(?:[\w, ]*\b)?{n.attr}\b[\w, ]* = |^import .*\b{n.attr}\b", f.read(), re.M):
                            out.append(f"{mod}.{n.attr}")
                    break
    return out


class Embedded(unittest.TestCase):
    def test_every_name_a_shell_script_takes_from_the_code_is_there(self):
        seen, bad = 0, []
        for p in scripts():
            with open(p, encoding="utf-8", errors="replace") as f:
                for piece in pieces(f.read()):
                    seen += "import host" in piece
                    bad += [f"{os.path.relpath(p, ROOT)}: {x}" for x in missing(piece)]
        self.assertEqual(seen, 1)                      # install.sh's firewall step is among what was read
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()

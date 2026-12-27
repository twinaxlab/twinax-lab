"""A lab id is kept as its lab file has it, capital letters included, and works everywhere (audit 12-08, M5; owner's
answer 4: never rewritten on open)."""
import os, re, sys, unittest

HERE = os.path.dirname(__file__)
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "agent"))
import capture, conrecd, display, launcher, twinaxnames, reserve


def pattern(module, name):
    """A server module's pattern read from its source (importing the engine's modules needs the installed tree)."""
    with open(os.path.join(ROOT, module + ".py"), encoding="utf-8") as f:
        line = next(l for l in f if l.startswith(name + " = "))
    scope = {"re": re}
    exec(line, scope)
    return scope[name] if hasattr(scope[name], "fullmatch") else re.compile(scope[name])

UP = "ABCDEF12-3456-4789-ABCD-0123456789AB"
LOW = UP.lower()


class EitherCase(unittest.TestCase):
    def test_every_part_takes_an_id_in_either_case(self):
        for name, rx in (("wanted", pattern("wanted", "LAB_ID")), ("day0files", pattern("day0files", "LAB_OK")), ("conrecd", conrecd.LAB_ID),
                         ("capture", capture.LAB_OK), ("display", display.LAB_OK), ("launcher", launcher.UUID_OK),
                         ("enginev1", pattern("enginev1", "LAB"))):
            for lab in (UP, LOW):
                self.assertTrue(rx.fullmatch(lab), f"{name} refuses {lab}")
            self.assertIsNone(rx.fullmatch(UP[:-1] + "G"), name)                 # still an id, not anything

    def test_a_units_name_is_read_back_whatever_the_ids_case(self):
        for lab in (UP, LOW):
            unit = twinaxnames.unit(lab, 3) + ".service"
            self.assertEqual(twinaxnames.parse_unit(unit), (lab[:8], 3))           # as the id has it: the keys compare equal
            self.assertEqual(twinaxnames.parse_scope(twinaxnames.scope(0, lab, 3)), (0, lab[:8], 3))
            self.assertTrue(reserve.UNIT_RX.fullmatch(unit))
        self.assertEqual(twinaxnames.tap(UP, 3, 0), twinaxnames.tap(LOW, 3, 0))      # a tap's name is lower-case by construction
        self.assertEqual(twinaxnames.parse_tap(twinaxnames.tap(UP, 3, 0))[0], LOW[:8])

    def test_no_lab_id_pattern_is_lower_case_only(self):
        """The whole class, so a new part cannot bring the fault back: a pattern for a whole lab id (8-4-4-4-12) or for a
        unit's name never spells out lower-case hex alone."""
        bad = []
        for base, _, files in os.walk(ROOT):
            if any(part in base for part in ("/tests", "/node_modules", "/app", "/www", "/native")):
                continue
            for f in files:
                if not f.endswith(".py"):
                    continue
                with open(os.path.join(base, f), encoding="utf-8") as src:
                    for n, line in enumerate(src, 1):
                        if re.search(r"\[0-9a-f\]\{8\}-\[0-9a-f\]\{4\}|\[0-9a-f\]\{8\}\(-\[0-9a-f\]\{4\}\)|\[a-f0-9\]\{8\}-\[a-f0-9\]\{4\}|"
                                     r"\[0-9a-f-\]\{36\}|twinax-\(?\[0-9a-f\]\{8\}", line):
                            bad.append(f"{os.path.relpath(os.path.join(base, f), ROOT)}:{n}")
        self.assertEqual(bad, [])

    def test_the_native_helpers_take_capitals_too(self):
        """Final audit A-10: the native reader left out every device of such a lab, so all of them read as gone at once, and
        the native recorder answered "bad lab id"."""
        import subprocess, tempfile
        units = os.path.join(ROOT, "agent", "bin", "x86_64", "twinax-units")
        with tempfile.TemporaryDirectory() as d:
            for lab in (UP, LOW):
                os.makedirs(f"{d}/twinax-{lab[:8]}-3.service")
                with open(f"{d}/twinax-{lab[:8]}-3.service/cgroup.events", "w") as f:
                    f.write("populated 1\nfrozen 0\n")
            out = subprocess.run([units, d, "twinax-"], capture_output=True, text=True, timeout=10)
            self.assertEqual(sorted(l.split()[0] for l in out.stdout.splitlines()), sorted(x[:8] for x in (UP, LOW)), out)


class NeverRewritten(unittest.TestCase):
    def test_opening_a_lab_through_the_api_keeps_its_capital_letter_id(self):
        import importlib.util
        import unl
        spec = importlib.util.spec_from_file_location("twx_eveapi_m5", os.path.join(ROOT, "eveapi", "__init__.py"),
                                                      submodule_search_locations=[os.path.join(ROOT, "eveapi")])
        pkg = importlib.util.module_from_spec(spec)
        sys.modules["twx_eveapi_m5"] = pkg
        spec.loader.exec_module(pkg)
        from twx_eveapi_m5 import labdoc
        tree = unl.load(f'<lab name="x" id="{UP}" version="1"/>')
        doc = labdoc.Doc(tree, "x.unl", None, 0, "lab.example")
        self.assertFalse(doc.fresh_id)
        self.assertEqual(doc.root.get("id"), UP)

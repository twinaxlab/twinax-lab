import importlib.util
import json
from pathlib import Path
import re
import shlex
import sys
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "twinax"))
import clusterspec
import devdefs

REFERENCE = ROOT / "reports" / "eve-iso-reference" / "templates"


class DeviceDefinitions(unittest.TestCase):
    def test_vpcs_and_unknown_names(self):
        self.assertIn("vpcs", devdefs.names())
        self.assertIsNone(devdefs.get("../vpcs", "GenuineIntel"))
        with self.assertRaises(KeyError):
            devdefs.apply_method("missing")
        definition = devdefs.get("vpcs", "GenuineIntel")
        self.assertEqual(definition["type"], "vpcs")
        self.assertEqual(clusterspec._opt({}, definition, "ethernet"), "1")
        definition["options"]["ethernet"]["value"] = 20
        self.assertEqual(clusterspec._opt({}, devdefs.get("vpcs", "GenuineIntel"), "ethernet"), "1")
        self.assertEqual(devdefs.apply_method("vpcs")["path"], "startup.vpc")
        self.assertEqual(devdefs.export_method("vpcs")["command"], "save {path}")

    def test_vendor_selection_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.yaml"
            path.write_text(
                "kind: qemu\ndisplay: {name: sample}\ndefaults: {ethernet: 1}\n"
                "variants:\n  intel: {qemu_nic: e1000}\n  amd: {qemu_nic: virtio}\n"
                "apply: {kind: file}\nexport: {kind: console}\n",
                encoding="utf-8",
            )
            with mock.patch.object(devdefs, "DEVICES", Path(tmp)):
                self.assertEqual(clusterspec._opt({}, devdefs.get("sample", "AuthenticAMD"), "qemu_nic"), "virtio")
                self.assertEqual(clusterspec._opt({}, devdefs.get("sample", "GenuineIntel"), "qemu_nic"), "e1000")
                self.assertEqual(clusterspec._opt({}, devdefs.get("sample", "other"), "qemu_nic"), "e1000")
                path.write_text(
                    "kind: qemu\ndisplay: {name: sample}\ndefaults: {}\n"
                    "variants:\n  amd: {qemu_nic: virtio}\napply: {}\nexport: {}\n",   # the reader's subset: flow maps of scalars
                    encoding="utf-8",
                )
                self.assertEqual(clusterspec._opt({}, devdefs.get("sample", "GenuineIntel"), "qemu_nic"), "virtio")

    def test_definitions_read_without_pyyaml_and_as_pyyaml_reads_them(self):
        """Full review A4: devdefs imported PyYAML, which no package of a master installs, so a master without it failed at
        its first device definition. It reads with the project's own reader now: the same values as PyYAML, and no
        `import yaml` anywhere on its path."""
        import subprocess
        code = ("import sys, builtins; real = builtins.__import__\n"
                "def imp(n, *a, **k):\n"
                "    if n == 'yaml' or n.startswith('yaml.'): raise ImportError('no PyYAML here')\n"
                "    return real(n, *a, **k)\n"
                "builtins.__import__ = imp; sys.path.insert(0, sys.argv[1]); import devdefs\n"
                "print(len([n for n in devdefs.names() if devdefs._read(n)]))")
        r = subprocess.run([sys.executable, "-c", code, str(ROOT / "twinax")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertEqual(int(r.stdout), len(devdefs.names()))
        for n in devdefs.names():
            self.assertEqual(devdefs._read(n), yaml.safe_load((devdefs.DEVICES / (n + ".yaml")).read_text()), n)
        # the three files rewritten into the reader's subset hold the values they had before (PyYAML's reading of the
        # files as they were, kept in fixtures/), not only what PyYAML reads in the new files (review of the fixes, A18)
        import json
        before = json.loads((Path(__file__).parent / "fixtures" / "devdefs-before-subset.json").read_text())
        self.assertEqual(sorted(before), ["mikrotik", "paloalto", "pfsense"])
        for n, want in before.items():
            self.assertEqual(devdefs._read(n), want, n)

    def test_a_custom_definition_is_listed_read_and_wins_over_a_built_in(self):
        """Full review 12-06 (D): custom templates live in the admin's folder (store.CUSTOM_DIR); devdefs listed only the
        built-ins, so a custom template could not be added to a lab or started."""
        from labyaml.yamlsub import dumps
        built_in = devdefs.names()[0]
        with tempfile.TemporaryDirectory() as tmp:
            doc = {"kind": "qemu", "display": {"name": "mine"}, "defaults": {"ethernet": 2}, "apply": {}, "export": {}}
            (Path(tmp) / "my-router.yaml").write_text(dumps(doc), encoding="utf-8")
            (Path(tmp) / (built_in + ".yaml")).write_text(dumps({**doc, "display": {"name": "override"}}), encoding="utf-8")
            (Path(tmp) / "-bad.yaml").write_text(dumps(doc), encoding="utf-8")
            with mock.patch.object(devdefs, "CUSTOM", Path(tmp)):
                self.assertIn("my-router", devdefs.names())
                self.assertNotIn("-bad", devdefs.names())
                self.assertEqual(devdefs.names().count(built_in), 1)
                self.assertEqual(devdefs._read("my-router")["display"]["name"], "mine")
                self.assertEqual(devdefs._read(built_in)["display"]["name"], "override")
        with mock.patch.object(devdefs, "CUSTOM", Path("/nonexistent-twinax-test")):
            self.assertNotEqual(devdefs._read(built_in)["display"].get("name"), "override")
        import subprocess                                                    # the folder comes from the environment
        r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import devdefs; print(devdefs.CUSTOM)",
                            str(ROOT / "twinax")], env={"TWINAX_CUSTOM_DEVICES": "/x/devices", "PATH": "/usr/bin:/bin"},
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "/x/devices", r.stderr)

    def test_an_old_platforms_template_with_a_built_ins_name_keeps_its_saved_configs(self):
        """Re-audit 12-14, D-N2: a moved-in (or imported) template named like a built-in hid that family's `apply` and
        `export`: its saved config was no longer given or read. Its own fields win."""
        from labyaml.yamlsub import dumps
        import cfgrunner
        was = cfgrunner.methods("vios")
        old = "type: qemu\nname: vIOS\ndescription: My vIOS\nicon: Router.png\nram: 2048\nethernet: 8\n"
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "vios.yaml").write_text(dumps(devdefs.from_templates({"intel": old})), encoding="utf-8")
            (Path(tmp) / "asa.yaml").write_text(dumps(devdefs.from_templates({"intel": old.replace("qemu", "docker")})), encoding="utf-8")
            (Path(tmp) / "iosv.yaml").write_text(dumps({**devdefs.from_templates({"intel": old}), "apply": {"kind": "none"}}), encoding="utf-8")
            with mock.patch.object(devdefs, "CUSTOM", Path(tmp)):
                self.assertEqual(cfgrunner.methods("vios"), was)
                self.assertEqual(devdefs.get("vios", "GenuineIntel")["ram"], 2048)
                self.assertEqual(cfgrunner.methods("asa")[0], {"kind": "none"})       # another kind of device: not its ways
                self.assertEqual(devdefs._read("iosv")["apply"], {"kind": "none"})    # what it says itself stays
                self.assertNotIn("export", devdefs._read("iosv"))                     # no built-in of that name

    def test_a_bad_custom_file_falls_back_to_the_built_in_and_is_left_out(self):
        """Review of the fixes 12-06, A16: one unreadable, cut-short or incomplete custom file raised, which emptied the
        whole device list (eveapi caught only ImportError) or broke a built-in type running labs use."""
        built_in = devdefs.names()[0]
        want = devdefs.get(built_in, "GenuineIntel")
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / (built_in + ".yaml")).write_text("kind: qemu\ndisplay: [unclosed\n", encoding="utf-8")   # cut short
            (Path(tmp) / "half.yaml").write_text("kind: qemu\n", encoding="utf-8")                          # no display
            (Path(tmp) / "list.yaml").write_text("- a\n- b\n", encoding="utf-8")                           # not a mapping
            (Path(tmp) / "bytes.yaml").write_bytes(b"\xff\xfe\x00garbage")                                 # not text
            shape = "kind: qemu\ndisplay:\n  name: X\ndefaults:\n  ram: 512\n"
            (Path(tmp) / "vlist.yaml").write_text(shape + "variants:\n  - amd\n  - intel\n", encoding="utf-8")   # audit 12-08, M73
            (Path(tmp) / "vinner.yaml").write_text(shape + "variants:\n  amd: fast\n", encoding="utf-8")
            (Path(tmp) / "method.yaml").write_text(shape + "export: console\n", encoding="utf-8")
            with mock.patch.object(devdefs, "CUSTOM", Path(tmp)), mock.patch("builtins.print"):
                names = devdefs.names()
                self.assertIn(built_in, names)
                for bad in ("half", "list", "bytes", "vlist", "vinner", "method"):
                    self.assertNotIn(bad, names)
                    self.assertIsNone(devdefs.get(bad, "GenuineIntel"))
                self.assertEqual(devdefs.get(built_in, "GenuineIntel"), want)        # the built-in, untouched

    def test_all_shipped_definitions_are_well_formed(self):
        self.assertTrue(devdefs.names())
        for name in devdefs.names():
            with self.subTest(name=name):
                for vendor in ("GenuineIntel", "AuthenticAMD"):
                    definition = devdefs.get(name, vendor)
                    self.assertIsInstance(definition["type"], str)
                    self.assertIsInstance(definition["name"], (str, int))   # a bare model number stays as the facts give it
                    self.assertIsInstance(definition["options"], dict)
                    for key, value in definition["options"].items():
                        self.assertEqual(value["value"], definition[key])
                for method in (devdefs.apply_method(name), devdefs.export_method(name)):
                    self.assertIsInstance(method, dict)
                    self.assertIsInstance(method["kind"], str)

    def test_methods_are_known_transports_with_valid_steps(self):
        apply_kinds = {"none", "config_disk", "console", "netns_commands", "iol_nvram", "startup_file", "dynamips_hypervisor"}
        export_kinds = {"none", "console", "console_file", "iol_nvram"}

        def walk(value, path):
            if isinstance(value, dict):
                for key, item in value.items():
                    # a method never carries a login of its own: credentials come from the node's settings
                    self.assertNotIn(str(key).lower(), {"password", "secret", "username", "user"}, path)
                    walk(item, f"{path}.{key}")
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    walk(item, f"{path}[{i}]")

        def steps(method, path):
            for i, step in enumerate(method.get("steps", [])):
                self.assertTrue({"expect", "send", "send_lines", "capture"} & set(step), f"{path} step {i}")
                for key in ("expect", "line_expect", "skip_if"):
                    if key in step:
                        re.compile(step[key])
            for key in ("done_marker", "error_marker", "wait_for"):
                if key in method:
                    re.compile(method[key])
            if method.get("kind") == "console" and "access" in method:
                self.assertEqual(method["access"], "node_settings", path)

        for name in devdefs.names():
            with self.subTest(name=name):
                apply, export = devdefs.apply_method(name), devdefs.export_method(name)
                self.assertIn(apply["kind"], apply_kinds)
                self.assertIn(export["kind"], export_kinds)
                for label, method in (("apply", apply), ("export", export)):
                    walk(method, f"{name}.{label}")
                    steps(method, f"{name}.{label}")
                    for nested in ("fallback", "running"):
                        if nested in method:
                            steps(method[nested], f"{name}.{label}.{nested}")
                if apply["kind"] == "config_disk":
                    self.assertIn("startup_config", str(apply["files"]))

    def test_a_done_marker_is_a_line_only_a_taken_config_prints(self):
        # what any boot prints, with or without a day-0 config: a prompt, a login, the boot's own commit (Junos commits
        # its configuration at every boot: "mgd: commit complete"), IOS's "Press RETURN"
        any_boot = ["Router>", "ciscoasa>", "ciscoasa> ", "ciscoasa#", "switch# ", "Switch>", "RP/0/RP0/CPU0:ios#", "root@vsrx>",
                    "root> ", "*A:vRR# ", "[admin@MikroTik] > ", "login: ", "Password:", "mgd: commit complete",
                    "Press RETURN to get started!", "Enter an option: "]
        seen = 0
        for name in devdefs.names():
            method = devdefs.apply_method(name)
            if not method.get("done_marker"):
                continue
            seen += 1
            marker = re.compile(method["done_marker"])
            for line in any_boot:
                self.assertIsNone(marker.search(line + "\n"), f"{name}: its done_marker matches {line!r}, which proves nothing")
        self.assertGreater(seen, 0)

    @unittest.skipUnless((REFERENCE / "intel").is_dir(), "reference templates not on this machine")
    def test_every_eve_ng_template_becomes_a_definition_twinax_reads_back(self):
        """Audit 12-13, D1-03: the move-in converts an old server's own templates (both CPU folders) with twinax's own
        YAML reader and writer (a master has no PyYAML); every real template must come through, its fields intact."""
        from labyaml.yamlsub import dumps
        names = sorted({p.name for p in REFERENCE.glob("*/*.yml")})
        self.assertGreater(len(names), 150)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(devdefs, "CUSTOM", Path(d)):
            for name in names:
                texts = {p.parent.name: p.read_text(encoding="utf-8") for p in REFERENCE.glob(f"*/{name}")}
                (Path(d) / name.replace(".yml", ".yaml")).write_text(dumps(devdefs.from_templates(texts)), encoding="utf-8")
                for vendor, maker in (("intel", "GenuineIntel"), ("amd", "AuthenticAMD")):
                    if vendor not in texts:
                        continue
                    want = yaml.safe_load(texts[vendor])
                    got = devdefs.get(name[:-4], maker)
                    for k, v in want.items():
                        if isinstance(v, float):             # twinax's reader keeps these as written: text
                            v = str(v)
                        self.assertEqual(got[k], str(v) if k in devdefs.DISPLAY else v, f"{vendor}/{name}: {k}")

    @unittest.skipUnless((REFERENCE / "intel").is_dir(), "reference templates not on this machine")
    def test_defined_families_match_reference_facts(self):
        # Coverage of every family is tools/devdefs-coverage.py (the lane's close); here only what is defined.
        spec = importlib.util.spec_from_file_location("devdefs_coverage", ROOT / "tools" / "devdefs-coverage.py")
        coverage = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(coverage)
        families, _missing, differences = coverage.check(REFERENCE, devdefs)
        differences = [d for d in differences if not d.startswith("amd/vtedge: eth_format")]   # the device says ge0/0 on every processor (Duet D-115)
        self.assertFalse(differences, f"compatibility differences: {differences[:20]}")
        self.assertTrue(set(devdefs.names()) <= set(families), "a definition has no reference family")

    def test_no_reference_description_or_comment_lines_copied(self):
        normalize = lambda s: " ".join(re.findall(r"[a-z0-9]+", s.lower()))
        reference_lines = set()
        paths = list(REFERENCE.glob("*/*.yml"))
        if not paths:
            self.skipTest("reference templates not on this machine")
        for path in paths:
            text = path.read_text(encoding="utf-8")
            description = (yaml.safe_load(text) or {}).get("description", "")
            lines = [str(description)] + [line.strip()[1:].strip() for line in text.splitlines()
                                         if line.strip().startswith("#")]
            reference_lines.update(normalize(line) for line in lines if len(normalize(line).split()) >= 6)
        authored = list((ROOT / "twinax" / "devices").glob("*"))
        authored += [ROOT / "twinax" / "devdefs.py", Path(__file__)]
        for path in authored:
            if path.is_file():
                for line in path.read_text(encoding="utf-8").splitlines():
                    normalized = normalize(line)
                    if len(normalized.split()) >= 6:
                        for reference in reference_lines:
                            self.assertNotIn(f" {reference} ", f" {normalized} ", f"{path.name}: {line}")

class EveryKeyIsRead(unittest.TestCase):
    """Audit 12-13, D1-07: `pci_mode`, `prep` and `keepalive` were carried in definitions and read by nothing (a key that
    looks honoured and is not). Every key of a definition's defaults is one the device code reads."""

    READ = {"based_on", "config_script", "console", "cpu", "cpulimit", "cstart", "dynamips_options", "eth_format", "eth_name", "ethernet",
            "idlepc", "init", "management_address", "modules", "needs_cpu", "nokia_type", "nvram", "qemu_arch", "qemu_nic", "qemu_options",
            "qemu_version", "ram", "serial", "shutdown", "slot_modules", "timos_license", "timos_line", "url"}

    def test_no_definition_carries_a_key_nothing_reads(self):
        here = Path(__file__).resolve().parents[2] / "devices"
        for f in sorted(here.glob("*.yaml")):
            d = yaml.safe_load(f.read_text()) or {}
            keys = set(d.get("defaults") or {}) - self.READ - {k for k in d.get("defaults") or {} if re.fullmatch(r"slot\d+", k)}
            self.assertEqual(keys, set(), f.name)

    def test_no_definition_ships_a_sign_in(self):
        """A34 (12-21): timoscpm.yaml carried a licence address with a user and password from the old templates."""
        here = Path(__file__).resolve().parents[2] / "devices"
        for f in sorted(here.glob("*.yaml")):
            self.assertIsNone(re.search(r"\w+://[^/\s:@]+:[^/\s@]*@", f.read_text()), f.name)


class SupportedImagesPage(unittest.TestCase):
    """docs/user/supported-images.md (owner 12-25: two lists, tested and supported, "so that people know how much to
    give"): written by tools/lead/images-page.py from the definitions, never by hand."""
    PAGE, TOOL = ROOT / "docs" / "user" / "supported-images.md", ROOT / "tools" / "lead" / "images-page.py"

    def setUp(self):
        if not self.PAGE.exists() or not self.TOOL.exists():
            self.skipTest("the user guide is not in this tree")
        spec = importlib.util.spec_from_file_location("images_page", self.TOOL)
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)

    def test_the_page_is_what_the_definitions_say(self):
        self.assertEqual(self.PAGE.read_text(encoding="utf-8"), self.tool.page(), "run tools/lead/images-page.py")

    def test_every_definition_is_on_the_page_once(self):
        import l6d_multivm
        top, low = self.tool.lists()
        parts = {q["family"] for b in l6d_multivm.BUNDLES.values() for v in b["variants"] for q in v["parts"]}
        whole = set(devdefs.names()) - parts | set(l6d_multivm.BUNDLES) | set(self.tool.CONTAINERS)
        self.assertEqual(len(top) + len(low) + len(whole & set(self.tool.NOT_YET)), len(whole))
        self.assertTrue(all(r[1] and r[2] for r in low))

    def test_the_tested_images_are_devices_twinax_has(self):
        import l6d_multivm
        known = set(devdefs.names()) | set(l6d_multivm.BUNDLES) | set(self.tool.CONTAINERS)
        rows = json.loads((ROOT / "twinax" / "devices" / "tested.json").read_text())
        self.assertEqual([r["id"] for r in rows if r["id"] not in known], [])
        self.assertEqual(len({r["id"] for r in rows}), len(rows))

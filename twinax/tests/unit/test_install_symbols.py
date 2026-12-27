"""Audit CB-18, CB-39, M-40 (2026-12-04): install.sh's own lines, run on temp folders.
- The Affinity symbols were renamed gns3-affinity-* -> twinax-affinity-*: the old names stay as hard links to the new files (labs
  and EVE-NG's pages that name them keep their pictures); an icon the repo no longer has is still removed; EVE's own stay.
- xterm.js ships in www/vendor/ and is checked against the committed SHA256SUMS before anything is installed; no CDN fetch."""
import hashlib, os, re, shutil, subprocess, tempfile, unittest

HERE = os.path.dirname(__file__)
TWINAX = os.path.abspath(os.path.join(HERE, "..", ".."))
SRC = open(os.path.join(TWINAX, "install.sh")).read()


class Symbols(unittest.TestCase):
    def run_block(self, src, icons):
        block = re.search(r"(?ms)^I=\$\{ICONS:-\$O/www/images/icons\}\n.*?^fi$", SRC).group(0)
        subprocess.run(["bash", "-ec", f'S="{src}"; ICONS="{icons}"\n' + block], check=True)

    def test_old_names_become_hard_links_and_stale_icons_go(self):
        with tempfile.TemporaryDirectory() as t:
            src, icons = os.path.join(t, "src"), os.path.join(t, "icons")
            os.makedirs(os.path.join(src, "symbols")); os.makedirs(icons)
            for n in ("twinax-affinity-square-blue-router.svg", "twinax-affinity-circle-blue-lan.svg", "twinax-carbon-vpn.svg"):
                open(os.path.join(src, "symbols", n), "w").write(n)
            # the server before the rename: the old files, one the repo dropped long ago, and EVE-NG's own icon
            for n in ("gns3-affinity-square-blue-router.svg", "gns3-affinity-square-blue-gone.svg", "gns3-classic-router.svg",
                      "twinax-carbon-old.svg", "Router.png"):
                open(os.path.join(icons, n), "w").write("old " + n)
            self.run_block(src, icons)
            have = sorted(os.listdir(icons))
            self.assertEqual(have, ["Router.png", "gns3-affinity-circle-blue-lan.svg", "gns3-affinity-square-blue-router.svg",
                                    "twinax-affinity-circle-blue-lan.svg", "twinax-affinity-square-blue-router.svg", "twinax-carbon-vpn.svg"])
            for old, new in (("gns3-affinity-square-blue-router.svg", "twinax-affinity-square-blue-router.svg"),
                             ("gns3-affinity-circle-blue-lan.svg", "twinax-affinity-circle-blue-lan.svg")):
                self.assertTrue(os.path.samefile(os.path.join(icons, old), os.path.join(icons, new)), old)
            self.assertEqual(open(os.path.join(icons, "gns3-affinity-square-blue-router.svg")).read(), "twinax-affinity-square-blue-router.svg")
            self.run_block(src, icons)                                       # a second install changes nothing
            self.assertEqual(sorted(os.listdir(icons)), have)

    def test_the_repo_has_no_gns3_named_symbol(self):
        self.assertFalse([f for f in os.listdir(os.path.join(TWINAX, "symbols")) if f.startswith("gns3-")])
        self.assertEqual(len([f for f in os.listdir(os.path.join(TWINAX, "symbols")) if f.startswith("twinax-affinity-")]), 137)


class Vendor(unittest.TestCase):
    CHECK = re.search(r"(?m)^\(cd \$S/www/vendor && sha256sum -c --quiet SHA256SUMS\).*$", SRC).group(0)

    def test_shipped_files_match_the_committed_sums(self):
        d = os.path.join(TWINAX, "www", "vendor")
        sums = dict(reversed(l.split("  ", 1)) for l in open(os.path.join(d, "SHA256SUMS")).read().splitlines())
        self.assertEqual(set(sums), {"xterm.js", "xterm.css", "addon-fit.js", "LICENSE-xterm.txt", "LICENSE-xterm-addon-fit.txt",
                                     "iron-remote-desktop.js", "iron-remote-desktop-rdp.js",                 # the RDP web client (L6b)
                                     "LICENSE-ironrdp-MIT.txt", "LICENSE-ironrdp-APACHE.txt", "THIRD-PARTY-ironrdp-crates.txt"})
        self.assertEqual(set(sums), {f for f in os.listdir(d) if f != "SHA256SUMS"})                           # nothing shipped unchecked
        for f, h in sums.items():
            self.assertEqual(hashlib.sha256(open(os.path.join(d, f), "rb").read()).hexdigest(), h, f)
        self.assertIn("Permission is hereby granted", open(os.path.join(d, "LICENSE-xterm.txt")).read())   # MIT text beside it
        for name in ("LICENSE-ironrdp-MIT.txt", "LICENSE-ironrdp-APACHE.txt"):                                 # its two licence texts beside it
            with open(os.path.join(d, name)) as f:
                self.assertRegex(f.read(), "Permission is hereby granted|Apache License")

    def test_every_crate_inside_the_remote_desktop_client_has_its_licence(self):
        """Duet C-507: 88 Rust packages inside the shipped WebAssembly, and only IronRDP's own licence beside it."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("crate_licenses", os.path.join(TWINAX, "..", "tools", "crate-licenses.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        with open(os.path.join(TWINAX, "www", "vendor", "THIRD-PARTY-ironrdp-crates.txt")) as f:
            named = re.findall(r"(?m)^- (\S+) (\S+) \(", f.read())
        self.assertGreater(len(named), 50)
        self.assertEqual(sorted(f"{n}-{v}" for n, v in named), m.wasm_crates())

    def test_a_changed_file_stops_the_install(self):
        with tempfile.TemporaryDirectory() as t:
            shutil.copytree(os.path.join(TWINAX, "www", "vendor"), os.path.join(t, "www", "vendor"))
            ok = subprocess.run(["bash", "-ec", f'S="{t}"\n{self.CHECK}\necho went-on'], capture_output=True, text=True)
            self.assertEqual((ok.returncode, ok.stdout.strip()), (0, "went-on"))
            open(os.path.join(t, "www", "vendor", "xterm.js"), "a").write("/* changed */")
            bad = subprocess.run(["bash", "-ec", f'S="{t}"\n{self.CHECK}\necho went-on'], capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1)
            self.assertNotIn("went-on", bad.stdout)

    def test_the_check_comes_before_anything_is_installed_and_nothing_is_fetched(self):
        self.assertLess(SRC.index(self.CHECK), SRC.index("mkdir -p $O"))
        self.assertNotRegex(SRC, r"cdn\.jsdelivr|curl ")


if __name__ == "__main__":
    unittest.main()

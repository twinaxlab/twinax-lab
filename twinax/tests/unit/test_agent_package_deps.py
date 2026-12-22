"""Every agent package brings what the machine needs to run every device type (user, 2026-11-30: "the user won't install
anything by hand"). member-hp got agent 0.7.5 and could run only QEMU: the packages never named the 32-bit libraries IOL
needs or vpcs, and the lead's install used `dpkg -i`, which installs no dependency at all."""
import os, re, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


def read(*p):
    with open(os.path.join(ROOT, *p)) as f:
        return f.read()


class Deps(unittest.TestCase):
    def test_caps_still_look_for_these(self):
        caps = read("twinax", "agent", "caps.py")              # if caps change what they look for, the lists below must follow
        for needle in ('"/lib/ld-linux.so.2"', "libgcc_s.so.1", "launcher.vpcs_bin()", "ctr.runtime()"):
            self.assertIn(needle, caps)

    def test_deb(self):
        control = read("twinax", "agent", "debian", "control")
        rec = re.search(r"^Recommends: (.*)$", control, re.M).group(1)
        for p in ("qemu-system-x86", "crun", "libc6-i386", "lib32gcc-s1", "lib32z1"):
            self.assertIn(p, rec)
        self.assertNotIn("vpcs", rec, "the distributions' vpcs is 0.5b2: it broke every VPCS start on server-1 (0.7.6)")

    def test_rpm(self):
        rec = re.search(r"^Recommends:\s+(.*)$", read("tools", "build-agent-rpm.sh"), re.M).group(1)
        for p in ("qemu-system-x86", "crun", "glibc(x86-32)", "libgcc(x86-32)", "libz.so.1"):
            self.assertIn(p, rec)
        self.assertNotIn("vpcs", rec)

    def test_every_package_starts_the_deps_step(self):
        """One path for .deb, .rpm and tar: the deps unit (deps.py: the machine's own package manager and names)."""
        post = read("twinax", "agent", "debian", "postinst")             # the tar install runs this same postinst
        self.assertIn("systemctl start --no-block twinax-agent-deps.service", post)
        rpm = read("tools", "build-agent-rpm.sh")
        self.assertIn("/usr/lib/systemd/system/twinax-agent-deps.service", rpm)
        self.assertIn("systemctl start --no-block twinax-agent-deps.service", rpm)
        self.assertIn('sh "$D/scripts/postinst" configure', read("tools", "build-agent-tar.sh"))
        unit = read("twinax", "agent", "systemd", "twinax-agent-deps.service")
        self.assertIn("ExecStart=/usr/sbin/twinax-agent deps", unit)
        self.assertIn("WantedBy=multi-user.target", unit)                  # each boot: a new kernel's extra modules



class ShippedVpcs(unittest.TestCase):
    """No distribution packages a usable VPCS (0.5b2 everywhere): twinax ships its own static build (upstream + its patch,
    user 2026-11-30), x86_64 and aarch64, and the launcher takes it first: the same VPCS on every machine."""

    def test_shipped_with_its_licence_and_listed(self):
        b = os.path.join(ROOT, "twinax", "agent", "bin")
        self.assertTrue(os.access(os.path.join(b, "x86_64", "vpcs"), os.X_OK))
        self.assertIn("Paul Meng", read("twinax", "agent", "bin", "VPCS-COPYING"))
        self.assertIn("agent/bin/x86_64/vpcs : VPCS 0.8.5", read("twinax", "NOTICE"))
        self.assertIn("No EVE-NG code or binary", read("twinax", "NOTICE"))
        out = __import__("subprocess").run([os.path.join(b, "x86_64", "vpcs"), "-v"], capture_output=True, text=True).stdout
        self.assertIn("0.8.5 (twinax lab build)", out)          # said on every console of it: never the internal name (12-21)
        self.assertTrue(os.path.exists(os.path.join(b, "aarch64", "vpcs")))
        self.assertIn("vpc_title", read("tools", "vpcs", "twinax-vpcs.patch"))

    def test_the_launcher_prefers_it(self):
        import sys
        sys.path.insert(0, os.path.join(ROOT, "twinax", "agent"))
        import launcher
        self.assertEqual(launcher.vpcs_bin.__defaults__[0][0], launcher.SHIPPED_VPCS)
        self.assertTrue(launcher.SHIPPED_VPCS.endswith(os.path.join("bin", __import__("platform").machine(), "vpcs")))


class NoVpcsHere(unittest.TestCase):
    """Fable review of 2026-11-30, item 6: a machine that cannot run the shipped VPCS says why, and a start is refused
    with that sentence, never handed to a distribution's vpcs on PATH."""

    def test_the_reason_and_the_refusal(self):
        import sys
        sys.path.insert(0, os.path.join(ROOT, "twinax", "agent"))
        import launcher
        from unittest import mock
        no = lambda p: None                                            # its banner cannot be read: it does not run here
        why = launcher.vpcs_why(version=no)
        self.assertIn("VPCS cannot run here", why)
        with mock.patch.object(launcher, "VPCS_BIN", None), mock.patch.object(launcher, "vpcs_why", lambda: why):
            with self.assertRaises(launcher.LaunchError) as e:
                launcher.vpcs_command({"node": 1, "name": "PC1", "ports": [], "console_port": 32897})
        self.assertIn("VPCS cannot run here", str(e.exception))


class Vpcs(unittest.TestCase):
    """Agent 0.7.6 installed the distribution's vpcs 0.5b2 into /usr/bin; the launcher took the first vpcs on PATH and
    every VPCS start on server-1 ended at once with its usage text (regression after-agent-076, 2026-11-30)."""

    def setUp(self):
        import sys
        sys.path.insert(0, os.path.join(ROOT, "twinax", "agent"))
        import launcher
        self.l = launcher

    def test_banners(self):
        v = self.l.vpcs_version
        self.assertEqual(v("x", run=lambda p: "Welcome to Virtual PC Simulator, version 1.3 (0.8.1)"), (0, 8))
        self.assertEqual(v("x", run=lambda p: "Welcome to Virtual PC Simulator, version 0.5b2"), (0, 5))
        self.assertIsNone(v("x", run=lambda p: "nothing"))

    def test_an_old_vpcs_on_path_is_never_taken(self):
        import tempfile
        d = tempfile.mkdtemp()
        old, eve = os.path.join(d, "vpcs"), os.path.join(d, "eve-vpcs")
        for p in (old, eve):
            open(p, "w").close(); os.chmod(p, 0o755)
        ver = {old: (0, 5), eve: (0, 8)}.get
        self.assertEqual(self.l.vpcs_bin((eve, "vpcs"), which=lambda c: old, version=ver), eve)
        self.assertIsNone(self.l.vpcs_bin(("/nonexistent/vpcs", "vpcs"), which=lambda c: old, version=ver))


if __name__ == "__main__":
    unittest.main()

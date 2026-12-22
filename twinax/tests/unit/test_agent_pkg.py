import json, os, shutil, subprocess, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.path.join(HERE, "..", "..", "agent")
TOOLS = os.path.join(HERE, "..", "..", "..", "tools")


class Pkg(unittest.TestCase):
    """The maintainer scripts run against a fake root with stub sysctl/systemctl/twinax-agent recording their calls."""

    def setUp(self):
        self.root = tempfile.mkdtemp(); self.bin = tempfile.mkdtemp(); self.log = os.path.join(self.bin, "calls")
        os.makedirs(os.path.join(self.root, "usr/lib/sysctl.d"))
        shutil.copy(os.path.join(AGENT, "sysctl/90-twinax.conf"), os.path.join(self.root, "usr/lib/sysctl.d/"))
        values = os.path.join(self.bin, "values.json")
        json.dump({"net.core.rmem_max": "212992", "net.core.wmem_max": "212992", "net.ipv4.tcp_mtu_probing": "0"}, open(values, "w"))
        stub = f'''#!/usr/bin/env python3
import json, sys
open("{self.log}", "a").write(" ".join(sys.argv) + "\\n")
v = json.load(open("{values}"))
a = sys.argv[1:]
if a[:1] == ["-n"]:
    print(v[a[1]])
elif "-w" in a:
    k, val = a[-1].split("=", 1); v[k] = val; json.dump(v, open("{values}", "w"))
elif "-p" in a:
    for l in open(a[-1]):
        if "=" in l and not l.startswith("#"):
            k, val = [x.strip() for x in l.split("=", 1)]; v[k] = val
    json.dump(v, open("{values}", "w"))
'''
        for name, body in (("sysctl", stub), ("systemctl", f'#!/bin/sh\necho "systemctl $*" >> "{self.log}"\n'),
                           ("twinax-agent", f'#!/bin/sh\necho "twinax-agent $*" >> "{self.log}"\nsleep 30\n')):
            p = os.path.join(self.bin, name); open(p, "w").write(body); os.chmod(p, 0o755)
        self.values = values
        self.env = {**os.environ, "TWINAX_ROOT": self.root, "PATH": self.bin + ":" + os.environ["PATH"]}

    def script(self, name, *args):
        return subprocess.run([os.path.join(AGENT, "debian", name), *args], env=self.env, capture_output=True, text=True, timeout=60)

    def vals(self):
        return json.load(open(self.values))

    def test_install_records_and_applies(self):
        self.assertEqual(self.script("postinst", "configure").returncode, 0)
        saved = json.load(open(os.path.join(self.root, "var/lib/twinax-agent/restore.json")))
        self.assertEqual(saved["sysctl"]["net.ipv4.tcp_mtu_probing"], "0")
        self.assertEqual(self.vals()["net.ipv4.tcp_mtu_probing"], "1")
        self.assertIn("enable --now twinax-agent.service", open(self.log).read())

    def test_upgrade_keeps_original_values(self):
        self.script("postinst", "configure"); self.script("postinst", "configure")   # second run = upgrade
        saved = json.load(open(os.path.join(self.root, "var/lib/twinax-agent/restore.json")))
        self.assertEqual(saved["sysctl"]["net.core.rmem_max"], "212992")

    def test_remove_restores_values(self):
        self.script("postinst", "configure")
        self.assertEqual(self.script("postrm", "remove").returncode, 0)
        self.assertEqual(self.vals(), {"net.core.rmem_max": "212992", "net.core.wmem_max": "212992", "net.ipv4.tcp_mtu_probing": "0"})
        self.assertTrue(os.path.isdir(os.path.join(self.root, "var/lib/twinax-agent")))   # state kept until purge

    def test_the_record_stays_while_the_values_could_not_be_put_back(self):
        """Audit 12-08, M94: the record of the machine's own kernel settings was deleted also when putting them back
        failed, and nothing was left to undo our values by."""
        self.script("postinst", "configure")
        rec = os.path.join(self.root, "var/lib/twinax-agent/restore.json")
        real = open(os.path.join(self.bin, "sysctl")).read()
        with open(os.path.join(self.bin, "sysctl"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")                             # the kernel refuses every write
        r = self.script("postrm", "remove")
        self.assertEqual(r.returncode, 0)
        self.assertTrue(os.path.exists(rec))
        self.assertIn("were not all put back", r.stderr)
        self.assertEqual(self.vals()["net.ipv4.tcp_mtu_probing"], "1")   # still ours
        with open(os.path.join(self.bin, "sysctl"), "w") as f:
            f.write(real)
        self.assertEqual(self.script("postrm", "remove").returncode, 0)  # a later removal puts them back
        self.assertFalse(os.path.exists(rec))
        self.assertEqual(self.vals()["net.ipv4.tcp_mtu_probing"], "0")

    def test_the_rpm_erase_keeps_the_record_while_the_values_could_not_be_put_back(self):
        """Final review 12-09, C24: the RPM's %postun removed the record whatever sysctl said (the .deb's M94 fix had
        not been carried over). Its restore part runs here against the fake root."""
        spec = open(os.path.join(TOOLS, "build-agent-rpm.sh")).read()
        part = spec.split("%postun\n", 1)[1].split('\nif [ "$1" = 0 ]; then\n    rm -rf', 1)[0]
        part = part.replace("/var/lib/twinax-agent", os.path.join(self.root, "var/lib/twinax-agent"))
        self.script("postinst", "configure")
        rec = os.path.join(self.root, "var/lib/twinax-agent/restore.json")
        real = open(os.path.join(self.bin, "sysctl")).read()
        with open(os.path.join(self.bin, "sysctl"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        r = subprocess.run(["sh", "-c", part, "sh", "0"], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertTrue(os.path.exists(rec), r.stderr)
        self.assertIn("were not all put back", r.stderr)
        with open(os.path.join(self.bin, "sysctl"), "w") as f:
            f.write(real)
        subprocess.run(["sh", "-c", part, "sh", "0"], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertFalse(os.path.exists(rec))
        self.assertEqual(self.vals()["net.ipv4.tcp_mtu_probing"], "0")

    def test_a_purge_keeps_the_record_while_the_values_are_not_back(self):
        """Codex part 3, E15: a purge deleted the agent's folder, the record of the machine's own settings with it, after
        putting them back had failed."""
        self.script("postinst", "configure")
        state = os.path.join(self.root, "var/lib/twinax-agent")
        open(os.path.join(state, "other"), "w").close()
        real = open(os.path.join(self.bin, "sysctl")).read()
        with open(os.path.join(self.bin, "sysctl"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        self.assertEqual(self.script("postrm", "purge").returncode, 0)
        self.assertEqual(os.listdir(state), ["restore.json"])              # the rest went, the record stayed
        with open(os.path.join(self.bin, "sysctl"), "w") as f:
            f.write(real)
        self.script("postrm", "purge")                                     # a later purge puts them back, then all goes
        self.assertFalse(os.path.exists(state))
        self.assertEqual(self.vals()["net.ipv4.tcp_mtu_probing"], "0")

    def test_purge_deletes_state(self):
        self.script("postinst", "configure")
        self.script("postrm", "purge")
        self.assertFalse(os.path.exists(os.path.join(self.root, "var/lib/twinax-agent")))
        self.assertEqual(self.vals()["net.ipv4.tcp_mtu_probing"], "0")

    def test_remove_without_master(self):
        """twinax-agent hangs (master gone): prerm still finishes within its caps (leave 8 s, cleanup 60 s:
        it takes the clouds and switches too since 12-13, E2-09) and stops the service."""
        import time
        t = time.time(); r = self.script("prerm", "remove")
        self.assertEqual(r.returncode, 0)
        self.assertLess(time.time() - t, 72)
        self.assertIn("systemctl stop twinax-agent.service", open(self.log).read())
        self.assertIn("twinax-agent cleanup", open(self.log).read())               # devices, taps, tunnels and memory savers go too

    def test_package_lists_every_installed_file(self):
        if not shutil.which("dpkg-deb"):
            self.skipTest("dpkg-deb not installed")
        dist = os.path.join(TOOLS, "..", "dist")
        before = {f: os.stat(os.path.join(dist, f)).st_mtime_ns for f in os.listdir(dist)} if os.path.isdir(dist) else {}
        out = tempfile.mkdtemp()                               # never into dist/: what is there is what the machines run (the undo)
        deb = subprocess.run([os.path.join(TOOLS, "build-agent-deb.sh")], capture_output=True, text=True, timeout=60, env={**os.environ, "TWINAX_DIST": out}).stdout.strip()
        self.assertTrue(deb.startswith(out + os.sep), deb)
        after = {f: os.stat(os.path.join(dist, f)).st_mtime_ns for f in os.listdir(dist)} if os.path.isdir(dist) else {}
        self.assertEqual(after, before)                        # a test run leaves the built packages exactly as they were
        listing = subprocess.run(["dpkg-deb", "--contents", deb], capture_output=True, text=True).stdout
        for f in ("./usr/sbin/twinax-agent", "./usr/lib/twinax-agent/twinax_agent.py", "./usr/lib/twinax-agent/caps.py",
                  "./usr/lib/twinax-agent/images.py", "./usr/lib/twinax-agent/launcher.py", "./usr/lib/twinax-agent/net.py",
                  "./lib/systemd/system/twinax-agent.service", "./usr/lib/sysctl.d/90-twinax.conf", "./usr/lib/twinax-agent/host.py",
                  "./lib/systemd/system/twinax-agent-down.service", "./lib/systemd/system-sleep/twinax-agent"):
            self.assertIn(f, listing)
        self.assertNotIn("./etc/", listing)                    # nothing left behind as a conffile after removal
        if shutil.which("rpmbuild") and shutil.which("rpm"):   # the same tested .deb repackaged as an .rpm (audit 12-13, E1-07):
            rpm = subprocess.run([os.path.join(TOOLS, "build-agent-rpm.sh"), deb], capture_output=True, text=True, timeout=120,
                                 env={**os.environ, "TWINAX_DIST": out}).stdout.strip()
            files = subprocess.run(["rpm", "-qlp", rpm], capture_output=True, text=True).stdout.split()
            self.assertIn("/usr/lib/twinax-agent/rpm-post", files)


if __name__ == "__main__":
    unittest.main()

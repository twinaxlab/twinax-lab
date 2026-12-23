"""deps.py: facts first, then each missing need under the names THIS distribution's package manager offers; a name it
lacks is a sentence, never a failed install (user, 2026-11-30: "behave like ansible ... not fail because the package is
Ubuntu's and this is Debian")."""
import json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import deps

OS = {
    "ubuntu24": 'ID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\n',
    "debian12": 'ID=debian\nVERSION_ID="12"\n',
    "debian10": 'ID=debian\nVERSION_ID="10"\n',
    "mint": 'ID=linuxmint\nID_LIKE="ubuntu debian"\nVERSION_ID="22"\n',
    "fedora": 'ID=fedora\nVERSION_ID=41\n',
    "rocky": 'ID="rocky"\nID_LIKE="rhel centos fedora"\nVERSION_ID="9.4"\n',
    "leap": 'ID="opensuse-leap"\nID_LIKE="suse opensuse"\nVERSION_ID="15.6"\n',
    "arch": 'ID=arch\n',
    "alpine": 'ID=alpine\nVERSION_ID=3.20.0\n',
    "unknown": 'ID=nixos\n',
}
PMS = {"debian": "apt-get", "rhel": "dnf", "suse": "zypper", "arch": "pacman", "alpine": "apk"}


class Machine:
    """A package manager that offers `offer` and records what it was asked to install."""

    def __init__(self, family, offer, fail=()):
        self.family, self.offer, self.fail, self.cmds = family, set(offer), set(fail), []

    def __call__(self, cmd, timeout=900, env=None):
        self.cmds.append(cmd)
        self.envs = getattr(self, "envs", []) + [env or {}]
        name = cmd[-1]
        if cmd[:2] == ["apt-cache", "policy"]:
            return 0, f"{name}:\n  Installed: (none)\n  Candidate: {'1.0' if name in self.offer else '(none)'}\n"
        if cmd[:2] in (["dnf", "-q"], ["zypper", "-n"], ["pacman", "-Si"]):
            return (0, name) if name in self.offer else (1, "no such package")
        if cmd[:2] == ["apk", "search"]:
            return 0, (name + "-1.0\n" if name in self.offer else "")
        if any(w in cmd for w in ("install", "add", "-S")) and "update" not in cmd:
            names = [c for c in cmd if c in self.offer]
            return (1, "refused") if self.fail & set(names) else (0, "ok")
        return 0, ""


class Deps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_on(self, osname, offer, arch="x86_64", missing=None, fail=(), stay=()):
        osr = os.path.join(self.tmp, "os-release")
        open(osr, "w").write(OS[osname])
        fam = deps.facts(osr, which=lambda c: "/usr/bin/" + c).get("family")
        m = Machine(fam, offer, fail)
        miss = set(missing if missing is not None else ("qemu", "iol", "crun", "zstd", "rsync", "modules"))
        state = os.path.join(self.tmp, "deps.json")
        with unittest.mock.patch.object(deps.platform, "machine", lambda: arch), \
                unittest.mock.patch.object(deps.platform, "release", lambda: "6.8.0-51-generic"):
            asked = set()
            def have(k):                       # missing at the first look; met afterwards unless the install could not meet it
                first = k not in asked
                asked.add(k)
                return k not in miss or (not first and k not in stay)
            r = deps.ensure(run=m, osr=osr, state=state, which=lambda c: "/usr/bin/" + c, have=have)
        self.assertEqual(json.load(open(state))["installed"], r["installed"])
        return r, m

    def test_captures_and_outside_dhcp_tools_come_with_the_agent(self):
        # the Fedora test master (12-06) had neither: captures and the outside networks' DHCP failed there
        r, m = self.run_on("ubuntu24", {"tcpdump", "dnsmasq-base", "dnsmasq"}, missing=("tcpdump", "dnsmasq"))
        self.assertEqual(set(r["installed"]), {"tcpdump", "dnsmasq-base"})       # never the full dnsmasq: it starts a service on 53
        r, m = self.run_on("fedora", {"tcpdump", "dnsmasq"}, missing=("tcpdump", "dnsmasq"))
        self.assertEqual(set(r["installed"]), {"tcpdump", "dnsmasq"})

    def test_families(self):
        for osname, fam in (("ubuntu24", "debian"), ("debian12", "debian"), ("mint", "debian"), ("fedora", "rhel"),
                            ("rocky", "rhel"), ("leap", "suse"), ("arch", "arch"), ("alpine", None)):   # Alpine: no systemd (M-42)
            osr = os.path.join(self.tmp, osname)
            open(osr, "w").write(OS[osname])
            self.assertEqual(deps.facts(osr, which=lambda c: "/usr/bin/" + c)["family"], fam, osname)

    def test_ubuntu_gets_its_own_names(self):
        r, m = self.run_on("ubuntu24", {"qemu-system-x86", "qemu-utils", "libc6-i386", "lib32gcc-s1", "crun", "vpcs", "zstd",
                                         "rsync", "linux-modules-extra-6.8.0-51-generic"})
        self.assertEqual(set(r["installed"]), {"qemu-system-x86", "qemu-utils", "libc6-i386", "lib32gcc-s1", "crun",
                                               "zstd", "rsync", "linux-modules-extra-6.8.0-51-generic"})
        self.assertFalse([c for c in m.cmds if "vpcs" in c], "the distribution's vpcs (0.5b2) is never installed")
        self.assertEqual(r["not_offered"], [])

    def test_debian_without_ubuntu_only_packages_does_not_fail(self):
        """Debian has no linux-modules-extra (its kernel has netem and vxlan); old Debian names libgcc lib32gcc1."""
        r, m = self.run_on("debian10", {"qemu-system-x86", "qemu-utils", "libc6-i386", "lib32gcc1", "crun", "zstd", "rsync"})
        self.assertIn("lib32gcc1", r["installed"])
        self.assertNotIn("lib32gcc-s1", r["installed"])
        self.assertEqual(r["failed"], [])
        self.assertTrue(any("linux-modules-extra" in s for s in r["not_offered"]), r["not_offered"])
        self.assertFalse([c for c in m.cmds if "install" in c and "lib32gcc-s1" in c], "never asks for a name not offered")

    def test_fedora_and_rocky_use_dnf_names(self):
        for osname in ("fedora", "rocky"):
            r, m = self.run_on(osname, {"qemu-kvm", "qemu-img", "glibc.i686", "libgcc.i686", "crun", "zstd", "rsync"})
            self.assertTrue({"qemu-kvm", "glibc.i686", "libgcc.i686", "crun"} <= set(r["installed"]), (osname, r))
            self.assertTrue(all(c[0] == "dnf" for c in m.cmds if "install" in c), m.cmds)

    def test_the_32bit_zlib_comes_by_itself_and_never_turns_iol_off(self):
        """Seen on server-1, 12-18: i86bi_linux_l2 (2013) ended at its start, "libz.so.1: cannot open shared object file"; the old
        server had it. A need of its own: a machine with the other two libraries gets it too, and IOL stays on where it is missing."""
        import caps
        for osname, name in (("ubuntu24", "lib32z1"), ("fedora", "zlib-ng-compat.i686"), ("rocky", "zlib.i686"), ("leap", "libz1-32bit"), ("arch", "lib32-zlib")):
            with self.subTest(osname):
                r, m = self.run_on(osname, {name}, missing=("iol_zlib",))
                self.assertEqual((r["installed"], r["failed"]), ([name], []))
        r, m = self.run_on("debian12", {"lib32z1"}, missing=("iol_zlib",), arch="aarch64")
        self.assertEqual(r["installed"], [])
        with tempfile.TemporaryDirectory() as d:
            gcc, loader = f"{d}/libgcc_s.so.1", f"{d}/ld-linux.so.2"
            def put(path, head):
                with open(path, "wb") as f:
                    f.write(head + bytes(60))
            put(loader, b"\x7fELF\x01")
            with unittest.mock.patch.object(caps, "IOL_LIBGCC", (gcc,)), unittest.mock.patch.object(caps, "IOL_LOADER", loader):
                have = deps.have_now(lambda *a, **k: (0, ""))
                # Arch keeps the 64-bit library where Fedora keeps the 32-bit one (/usr/lib): its name alone says nothing
                for head, there in ((None, False), (b"", False), (b"\x7fELF\x02", False), (b"\x7fELF\x01", True)):
                    with self.subTest(head=head):
                        if head is not None:
                            put(gcc, head); put(f"{d}/libz.so.1", head)
                        self.assertEqual((have("iol_zlib"), have("iol")), (there, there))
                os.remove(f"{d}/libz.so.1")
                with unittest.mock.patch.object(caps.os, "access", lambda *a: True):
                    self.assertTrue(caps._iol(loader, None, (gcc,)))
        # openSUSE Leap 15.6: libgcc_s1-32bit has /lib/libgcc_s.so.1, libz1-32bit has /usr/lib/libz.so.1 (its packages, 12-18)
        self.assertIn("/lib/libgcc_s.so.1", caps.IOL_LIBGCC)
        self.assertIn("/usr/lib/libgcc_s.so.1", caps.IOL_LIBGCC)

    def test_an_rpm_still_at_work_is_waited_for(self):
        """Seen on a test master, 12-18: this step starts inside twinax's own install; dnf gives up at once on rpm's lock
        ("Transaction failed: Rpm transaction failed"), and the new library came only with the next boot."""
        for osname in ("fedora", "leap"):
            with self.subTest(osname):
                osr, held, waits = os.path.join(self.tmp, "os-release"), [True, True, True], []
                with open(osr, "w") as f:
                    f.write(OS[osname])
                fam = deps.facts(osr, which=lambda c: "/usr/bin/" + c)["family"]
                name = {"rhel": "zlib-ng-compat.i686", "suse": "libz1-32bit"}[fam]
                m = Machine(fam, {name})
                run = lambda cmd, **k: (1, "Rpm transaction failed.") if "install" in cmd and held else m(cmd, **k)
                def have(key):
                    return key != "iol_zlib" or any("install" in c for c in m.cmds)
                r = deps.ensure(run, osr, os.path.join(self.tmp, "deps.json"), lambda c: "/usr/bin/" + c, have,
                                busy=lambda: bool(held), sleep=lambda s: (waits.append(s), held.pop()))
                self.assertEqual((r["installed"], r["failed"], len(waits)), ([name], [], 3))
        waits = []                                              # held for good: the wait ends, the answer says what failed
        r = deps.ensure(lambda cmd, **k: (1, "Rpm transaction failed.") if "install" in cmd else (0, ""), osr, os.path.join(self.tmp, "deps.json"),
                        lambda c: "/usr/bin/" + c, lambda key: key != "iol_zlib", busy=lambda: True, sleep=waits.append)
        self.assertTrue(r["failed"])
        self.assertEqual(sum(waits), deps.APT_LOCK_S)           # once, not again for each name

    def test_a_zypper_still_at_work_is_waited_for_by_the_questions_too(self):
        """Asked on Leap 15.6, 12-18: beside a running zypper, `zypper info` ends at once with 7; with ZYPP_LOCK_TIMEOUT it
        waits. Read as an answer, the 7 made every name "not offered" until the next boot."""
        osr, m = os.path.join(self.tmp, "os-release"), Machine("suse", {"libz1-32bit"})
        with open(osr, "w") as f:
            f.write(OS["leap"])
        def run(cmd, env=None, **k):
            if cmd[0] == "zypper" and not int((env or {}).get("ZYPP_LOCK_TIMEOUT") or 0):
                return 7, "System management is locked by the application with pid 357 (zypper)."
            return m(cmd, env=env)
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("ZYPP_LOCK_TIMEOUT", None)
            r = deps.ensure(run, osr, os.path.join(self.tmp, "deps.json"), lambda c: "/usr/bin/" + c,
                            lambda key: key != "iol_zlib" or any("install" in c for c in m.cmds), busy=lambda: False)
        self.assertEqual((r["installed"], r["not_offered"], r["failed"]), (["libz1-32bit"], [], []))

    def test_rpms_lock_is_read_never_taken(self):
        path = os.path.join(self.tmp, ".rpm.lock")
        self.assertFalse(deps.rpm_busy((path,)))                                    # no rpm here
        open(path, "w").close()
        self.assertFalse(deps.rpm_busy((path,)))
        hold = subprocess.Popen([sys.executable, "-c", "import fcntl, sys; f = open(sys.argv[1], 'r+'); fcntl.lockf(f, fcntl.LOCK_EX); "
                                 "print(1, flush=True); sys.stdin.read()", path], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            hold.stdout.readline()
            self.assertTrue(deps.rpm_busy((self.tmp + "/none", path)))
        finally:
            hold.stdin.close(); hold.wait(10); hold.stdout.close()
        self.assertFalse(deps.rpm_busy((path,)))

    def test_arm_never_asks_for_32bit_x86_libraries(self):
        r, m = self.run_on("debian12", {"qemu-system-x86", "qemu-utils", "crun", "vpcs", "zstd", "rsync", "libc6-i386"}, arch="aarch64")
        self.assertNotIn("libc6-i386", r["installed"])

    def test_one_refused_name_never_blocks_the_others(self):
        r, m = self.run_on("ubuntu24", {"crun", "zstd"}, missing=("crun", "zstd"), fail={"zstd"})
        self.assertEqual(r["installed"], ["crun"])
        self.assertTrue(r["failed"] and r["failed"][0].startswith("zstd"))

    def test_an_install_that_does_not_meet_the_need_is_not_reported_installed(self):
        """Fable review of 2026-11-30, item 5: rc 0 is not proof (kernel extras for the newest kernel, not the running one)."""
        r, m = self.run_on("fedora", {"kernel-modules-extra"}, missing=("modules",), stay=("modules",))
        self.assertEqual(r["installed"], [])
        self.assertTrue(r["failed"] and "still not met" in r["failed"][0], r["failed"])

    def test_apt_never_removes_a_package(self):
        r, m = self.run_on("ubuntu24", {"crun"}, missing=("crun",))
        self.assertTrue([c for c in m.cmds if c[:1] == ["apt-get"] and "install" in c and "--no-remove" in c], m.cmds)

    def test_apt_never_restarts_services(self):
        """needrestart's apt hook must never restart a service (a device unit is one): NEEDRESTART_SUSPEND on every apt
        call the agent makes (review 2026-12-02, R3)."""
        r, m = self.run_on("ubuntu24", {"crun"}, missing=("crun",))
        apt = [e for c, e in zip(m.cmds, m.envs) if c[:1] == ["apt-get"]]
        self.assertTrue(apt)
        self.assertTrue(all(e.get("NEEDRESTART_SUSPEND") == "1" for e in apt), apt)

    def test_nothing_missing_touches_nothing(self):
        r, m = self.run_on("ubuntu24", {"crun"}, missing=())
        self.assertEqual((r["installed"], m.cmds), ([], []))

    def test_unknown_system_says_so(self):
        r, m = self.run_on("unknown", set(), missing=("crun",))
        self.assertEqual(r["installed"], [])
        self.assertTrue(r["not_offered"] and "no known package manager" in r["not_offered"][0])

    def test_never_raises(self):
        def boom(*a, **k):
            raise RuntimeError("x")
        osr = os.path.join(self.tmp, "os-release"); open(osr, "w").write(OS["ubuntu24"])
        r = deps.ensure(run=boom, osr=osr, state=os.path.join(self.tmp, "d.json"), which=lambda c: "/usr/bin/" + c, have=lambda k: False)
        self.assertTrue(r["failed"])


import unittest.mock  # noqa: E402  (used above through unittest.mock)

if __name__ == "__main__":
    unittest.main()


class Rhel(unittest.TestCase):
    """Audit M-21 (12-04): a minimal RHEL-family member had no `tc` (every cable and link condition failed there) and its
    qemu-kvm, at /usr/libexec/qemu-kvm, was not taken for QEMU until twinax's own QEMU was pushed."""
    def test_tc_is_a_need_with_each_familys_package(self):
        import deps
        f = {"arch": "x86_64", "kernel": "5.14", "family": "rhel"}
        got = {k: names for k, _, names in deps.needs(f, lambda key: key != "tc")}
        self.assertEqual(got, {"tc": [["iproute-tc"]]})
        self.assertEqual({k: n for k, _, n in deps.needs({**f, "family": "debian"}, lambda key: key != "tc")}["tc"], [["iproute2"]])

    def test_rhels_qemu_kvm_is_taken_when_no_qemu_system_is_there(self):
        import twinaxqemu, shutil, platform
        from unittest.mock import patch
        with patch.object(twinaxqemu.os, "access", lambda p, m: p == twinaxqemu.RHEL_KVM), \
                patch.object(shutil, "which", lambda n: None), patch.object(platform, "machine", lambda: "x86_64"):
            self.assertEqual(twinaxqemu.bin("qemu-system-x86_64"), twinaxqemu.RHEL_KVM)
            self.assertEqual(twinaxqemu.bin("qemu-system-aarch64"), "qemu-system-aarch64")     # another type: never qemu-kvm
        with patch.object(twinaxqemu.os, "access", lambda p, m: True), patch.object(shutil, "which", lambda n: "/usr/bin/" + n):
            self.assertTrue(twinaxqemu.bin("qemu-system-x86_64").endswith("/current/bin/qemu-system-x86_64"))   # twinax's own first


class NoSystemd(unittest.TestCase):
    """Audit M-42 (D-7): deps listed Alpine (OpenRC), where every launch then failed; the package now refuses a machine
    without systemd before it changes anything."""
    def test_the_package_refuses_a_machine_without_systemd(self):
        import subprocess
        pre = os.path.join(HERE, "..", "..", "agent", "debian", "preinst")
        src = open(pre).read()
        self.assertIn("/run/systemd/system", src)
        # its own subject only: the machine is said to have no EVE-NG, so the EVE-NG refusal never answers first (on a
        # twinax master with EVE-NG, server-1, it did: fifth review 12-06)
        env = {**os.environ, "TWINAX_EVE_ROOT": "/nonexistent-twinax-test-eve", "TWINAX_ROOT": "/nonexistent-twinax-test-root"}
        r = subprocess.run(["sh", "-c", src.replace("/run/systemd/system", "/nonexistent-run-systemd"), "preinst", "install"],
                           capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs systemd", r.stderr)
        ok = subprocess.run(["sh", pre, "install"], capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(ok.returncode, 0 if os.path.isdir("/run/systemd/system") else 1)


class Arm64(unittest.TestCase):
    def test_qemu_is_probed_for_this_machines_own_type(self):
        """Audit M-41: QEMU was probed as qemu-system-x86_64 on every machine; an arm64 member reported none."""
        import caps, platform
        from unittest.mock import patch
        for m, want in (("aarch64", "qemu-system-aarch64"), ("arm64", "qemu-system-aarch64"), ("x86_64", "qemu-system-x86_64")):
            with patch.object(platform, "machine", lambda m=m: m):
                self.assertEqual(caps.qemu_system(), want)


class Master(unittest.TestCase):
    """F26 (12-23): the SSH console server needs python3-asyncssh on the master only; a member is never given it."""
    def test_only_a_master_asks_for_asyncssh(self):
        import deps
        f = {"arch": "x86_64", "kernel": "6.1", "family": "debian"}
        missing = lambda key: key != "asyncssh"                   # have(key): everything but asyncssh is here
        self.assertEqual(deps.needs(f, missing), [])
        self.assertEqual([(k, n) for k, _, n in deps.needs({**f, "master": True}, missing)], [("asyncssh", [["python3-asyncssh"]])])
        self.assertEqual(deps.needs({**f, "master": True}, lambda key: True), [])

    def test_facts_say_whether_the_server_is_here(self):
        import deps
        from unittest import mock
        with tempfile.NamedTemporaryFile("w", suffix="os-release") as osr:
            osr.write("ID=ubuntu\n")
            osr.flush()
            with mock.patch.object(deps, "MASTER", osr.name):
                self.assertTrue(deps.facts(osr.name, lambda c: "/usr/bin/" + c)["master"])
            with mock.patch.object(deps, "MASTER", osr.name + ".none"):
                self.assertFalse(deps.facts(osr.name, lambda c: "/usr/bin/" + c)["master"])

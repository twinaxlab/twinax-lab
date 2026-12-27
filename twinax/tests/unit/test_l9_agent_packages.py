"""L9 items 1 and 2: what Part 1 of the EVE removal found on real distributions.

1. Fedora, SELinux enforcing: no container or IOL device started on a member. systemd ran the console recorder from
   /usr/lib/twinax-agent/twinax-console-run, labelled lib_t, so it stayed in systemd's own domain (init_t), which may not make
   a device's console socket (AVC denied { create } ... console.sock). Every package now ships the policy module
   twinax_agent (file labels only: the agent's programs get bin_t) and loads it where SELinux is on, removed with the agent.
2. The tar installer installed none of its dependencies (the deb and the rpm bring them): it now installs them with the
   machine's own package manager, found by what is installed there, and says what it could not install."""
import ctypes, ctypes.util, json, os, re, shutil, subprocess, sys, tarfile, tempfile, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
SEL = os.path.join(ROOT, "tools", "agent-selinux")
HELPER, CIL = os.path.join(SEL, "twinax-selinux"), os.path.join(SEL, "twinax_agent.cil")
HOSTDEPS = os.path.join(ROOT, "tools", "agent-tar", "hostdeps")
AGENT = os.path.join(ROOT, "twinax", "agent")


def read(p):
    with open(p) as f:
        return f.read()


def stub(d, name, body):
    p = os.path.join(d, name)
    with open(p, "w") as f:
        f.write(body)
    os.chmod(p, 0o755)


def links(d, names):
    """A PATH of only these commands (and the stubs put beside them): a real semodule, ip or ping stays out of the test."""
    for n in names:
        w = shutil.which(n)
        if w:
            os.symlink(w, os.path.join(d, n))


# ---------------------------------------------------------------------------------------------------- item 1: SELinux
BASE = b"""
(class file (read execute)) (class process (transition)) (classorder (file process))
(sid kernel) (sidorder (kernel)) (mls true) (handleunknown allow)
(sensitivity s0) (sensitivityorder (s0)) (category c0) (categoryorder (c0)) (sensitivitycategory s0 (c0))
(user system_u) (role object_r) (role system_r) (type bin_t) (type lib_t)
(roletype object_r bin_t) (roletype object_r lib_t) (roletype system_r lib_t)
(userrole system_u object_r) (userrole system_u system_r) (userlevel system_u (s0)) (userrange system_u ((s0) (s0)))
(sidcontext kernel (system_u system_r lib_t ((s0) (s0))))
(allow lib_t bin_t (file (read)))
(filecon "/usr/lib(/.*)?" any (system_u object_r lib_t ((s0) (s0))))
"""


def compile_cil(module):
    """libsepol's own CIL compiler (what semodule runs) on a small base policy that declares the names a distribution's
    policy has, plus the module: -> its file contexts as text, or None when it does not compile."""
    lib = ctypes.CDLL(ctypes.util.find_library("sepol") or "libsepol.so.2")
    lib.cil_filecons_to_string.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t)]
    db = ctypes.c_void_p()
    lib.cil_set_log_level(0)
    if lib.cil_db_init(ctypes.byref(db)) != 0:
        return None
    try:
        for name, data in ((b"base", BASE), (b"twinax_agent", module)):
            if lib.cil_add_file(db, name, data, len(data)) != 0:
                return None
        if lib.cil_compile(db) != 0:
            return None
        out, size = ctypes.c_char_p(), ctypes.c_size_t()
        if lib.cil_filecons_to_string(db, ctypes.byref(out), ctypes.byref(size)) != 0:
            return None
        return ctypes.string_at(out, size.value).decode()
    finally:
        lib.cil_db_destroy(ctypes.byref(db))


def have_libsepol():
    try:
        ctypes.CDLL(ctypes.util.find_library("sepol") or "libsepol.so.2").cil_compile
        return True
    except (OSError, AttributeError):
        return False


@unittest.skipUnless(have_libsepol() and shutil.which("selabel_lookup"), "libsepol / selabel_lookup not on this machine")
class PolicyModule(unittest.TestCase):
    """The module, through the SELinux tools: it compiles, and the agent's programs get bin_t, nothing else changes."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def label(self, fc_text, path, validate=False):
        fc = os.path.join(self.d, "fc")
        with open(fc, "w") as f:
            f.write(fc_text)
        r = subprocess.run(["selabel_lookup", *(["-v"] if validate else []), "-r", "-b", "file", "-k", path, "-t", str(0o100000), "-f", fc],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout.split()[-1].split(":")[2]

    def test_programs_become_bin_t_and_nothing_else_moves(self):
        fc = compile_cil(read(CIL).encode())
        self.assertIsNotNone(fc, "the module does not compile")
        for p in ("/usr/lib/twinax-agent/twinax-console-run", "/usr/lib/twinax-agent/bin/x86_64/twinax-console",
                  "/usr/lib/twinax-agent/bin/aarch64/twinax-iol", "/usr/lib/twinax-agent/bin/x86_64/vpcs"):
            self.assertEqual(self.label(fc, p), "bin_t", p)
        for p in ("/usr/lib/twinax-agent/launcher.py", "/usr/lib/twinax-agent/selinux/twinax_agent.cil", "/usr/lib/twinax-agent/binx",
                  "/usr/lib/twinax-agent/twinax-console-run.bak"):
            self.assertEqual(self.label(fc, p), "lib_t", p)

    def test_a_broken_module_is_caught(self):
        """The check itself: a module naming a type no policy has does not compile."""
        self.assertIsNone(compile_cil(read(CIL).encode().replace(b"bin_t", b"twinax_bin_t")))

    def test_labels_only_no_rule_and_no_new_type(self):
        """Nothing allowed beyond what the distribution gives any program: only filecon statements."""
        forms = [l.strip() for l in read(CIL).splitlines() if l.strip() and not l.strip().startswith(";")]
        self.assertTrue(forms)
        self.assertTrue(all(f.startswith("(filecon ") for f in forms), forms)

    @unittest.skipUnless(os.path.exists("/sys/fs/selinux/policyvers"), "no SELinux policy loaded here")
    def test_contexts_exist_in_this_machines_policy(self):
        """On a machine with a loaded policy (a Fedora workstation): its own policy knows every context the module uses."""
        fc = compile_cil(read(CIL).encode())
        self.assertEqual(self.label(fc, "/usr/lib/twinax-agent/twinax-console-run", validate=True), "bin_t")


class Helper(unittest.TestCase):
    """twinax-selinux against a fake root and a fake selinuxfs, with stub semodule / restorecon / chcon / setenforce."""

    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.root, self.fs, self.bin = (os.path.join(self.t, x) for x in ("root", "selinuxfs", "bin"))
        for p in ("usr/lib/twinax-agent/bin/x86_64", "usr/lib/twinax-agent/selinux", "usr/sbin", "usr/lib/systemd/system"):
            os.makedirs(os.path.join(self.root, p))
        for p in ("usr/lib/twinax-agent/twinax-console-run", "usr/lib/twinax-agent/bin/x86_64/twinax-console", "usr/sbin/twinax-agent",
                  "usr/lib/systemd/system/twinax-agent.service", "usr/lib/systemd/system/twinax-console.service"):
            stub(self.root, p, "")
        shutil.copy(CIL, os.path.join(self.root, "usr/lib/twinax-agent/selinux/twinax_agent.cil"))
        os.makedirs(self.fs)
        with open(os.path.join(self.fs, "enforce"), "w") as f:
            f.write("1")
        os.makedirs(self.bin)
        links(self.bin, ("cmp", "mktemp", "cp", "rm", "mkdir", "dirname", "grep", "cat", "ls"))
        self.log, self.mods = os.path.join(self.t, "calls"), os.path.join(self.t, "modules")
        open(self.mods, "w").close()
        py = sys.executable
        stub(self.bin, "semodule", f"""#!{py}
import shutil, sys
a = sys.argv[1:]
open({self.log!r}, "a").write("semodule " + " ".join(a) + "\\n")
mods = open({self.mods!r}).read().split()
if a == ["-l"]:
    print("\\n".join(["base"] + mods))
elif a[:1] == ["-i"]:
    if open({self.t!r} + "/fail-i", "a+").tell():
        sys.exit(3)
    shutil.copy(a[1], {self.t!r} + "/loaded.cil")
    open({self.mods!r}, "w").write(" ".join(set(mods) | {{a[1].rsplit("/", 1)[-1][:-4]}}))
elif a[:1] == ["-r"]:
    open({self.mods!r}, "w").write(" ".join(m for m in mods if m != a[1]))
""")
        for name in ("restorecon", "chcon", "setenforce"):
            stub(self.bin, name, f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n')
        self.env = {"PATH": self.bin, "TWINAX_ROOT": self.root, "SELINUXFS": self.fs}

    def run_helper(self, *args, path=None):
        return subprocess.run(["/bin/sh", HELPER, *args], env={**self.env, **({"PATH": path} if path else {})},
                              capture_output=True, text=True, timeout=60)

    def calls(self):
        return read(self.log).splitlines() if os.path.exists(self.log) else []

    def test_install_loads_the_module_once_and_relabels(self):
        r = self.run_helper("install")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(os.path.join(self.t, "loaded.cil")), read(CIL))     # loaded under its module name
        self.assertIn("twinax_agent", read(self.mods))
        c = self.calls()
        for p in ("usr/lib/twinax-agent", "usr/sbin/twinax-agent", "usr/lib/systemd/system/twinax-agent.service"):
            self.assertIn(f"restorecon -R -F {self.root}/{p}", c)
        self.assertLess(c.index(next(x for x in c if x.startswith("semodule -i"))), c.index(next(x for x in c if x.startswith("restorecon"))))
        open(self.log, "w").close()
        self.assertEqual(self.run_helper("install").returncode, 0)                 # an upgrade with the same module
        self.assertFalse([x for x in self.calls() if x.startswith("semodule -i")], "the policy was rebuilt for nothing")
        self.assertIn(f"restorecon -R -F {self.root}/usr/lib/twinax-agent", self.calls())
        with open(os.path.join(self.root, "usr/lib/twinax-agent/selinux/twinax_agent.cil"), "a") as f:
            f.write("; changed\n")
        self.run_helper("install")                                                # a new version of the module: loaded
        self.assertTrue([x for x in self.calls() if x.startswith("semodule -i")])

    def test_remove_unloads_it(self):
        self.run_helper("install")
        self.assertEqual(self.run_helper("remove").returncode, 0)
        self.assertIn("semodule -r twinax_agent", self.calls())
        self.assertNotIn("twinax_agent", read(self.mods))
        self.assertFalse(os.path.exists(os.path.join(self.root, "var/lib/twinax-agent/selinux-module.cil")))

    def test_selinux_off_touches_nothing(self):
        os.remove(os.path.join(self.fs, "enforce"))
        r = self.run_helper("install")
        self.assertEqual((r.returncode, self.calls()), (0, []))

    def test_permissive_still_gets_the_labels(self):
        """Labels are right whatever the mode: a machine set enforcing later works the same."""
        with open(os.path.join(self.fs, "enforce"), "w") as f:
            f.write("0")
        self.run_helper("install")
        self.assertTrue([x for x in self.calls() if x.startswith("semodule -i")])

    def test_without_semodule_the_programs_are_labelled_and_it_says_so(self):
        os.remove(os.path.join(self.bin, "semodule"))
        r = self.run_helper("install")
        self.assertEqual(r.returncode, 0)
        self.assertIn("policycoreutils", r.stderr)
        self.assertIn(f"chcon -t bin_t {self.root}/usr/lib/twinax-agent/twinax-console-run {self.root}/usr/lib/twinax-agent/twinax-python", self.calls())
        self.assertIn(f"chcon -R -t bin_t {self.root}/usr/lib/twinax-agent/bin", self.calls())

    def test_a_relabel_that_fails_fails_the_install_where_selinux_enforces(self):
        """Full review 12-06, A19: restorecon's result was not looked at."""
        stub(self.bin, "restorecon", f'#!/bin/sh\necho "restorecon $*" >> "{self.log}"\nexit 1\n')
        r = self.run_helper("install")
        self.assertEqual(r.returncode, 1)
        self.assertIn("restorecon could not label", r.stderr)
        with open(os.path.join(self.fs, "enforce"), "w") as f:
            f.write("0")
        self.assertEqual(self.run_helper("install").returncode, 0)          # permissive: said, nothing refused yet

    def test_check_says_when_the_programs_are_not_labelled(self):
        """A19: `twinax-selinux check` is the update's health check of the labels."""
        self.run_helper("install")
        label = os.path.join(self.t, "label")
        os.unlink(os.path.join(self.bin, "ls"))                         # a link to the real ls: replaced, never written through
        stub(self.bin, "ls", f'#!/bin/sh\nshift; echo "system_u:object_r:$(cat {label}):s0 $1"\n')
        with open(label, "w") as f:
            f.write("bin_t")
        self.assertEqual(self.run_helper("check").returncode, 0)
        with open(label, "w") as f:
            f.write("user_tmp_t")
        r = self.run_helper("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not labelled bin_t", r.stderr)
        with open(os.path.join(self.fs, "enforce"), "w") as f:
            f.write("0")
        self.assertEqual(self.run_helper("check").returncode, 0)

    def test_a_refused_load_is_said(self):
        stub(self.t, "fail-i", "x")
        r = self.run_helper("install")
        self.assertEqual(r.returncode, 1)
        self.assertIn("could not be loaded", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, "var/lib/twinax-agent/selinux-module.cil")))

    def test_never_turns_selinux_off(self):
        for a in ("install", "remove", "status"):
            self.run_helper(a)
        self.assertFalse([x for x in self.calls() if x.startswith("setenforce")])
        self.assertEqual(read(os.path.join(self.fs, "enforce")), "1")
        for f in (HELPER, CIL, os.path.join(AGENT, "debian", "postinst"), os.path.join(ROOT, "tools", "build-agent-rpm.sh")):
            self.assertNotIn("setenforce", read(f))
            self.assertNotRegex(read(f), r"SELINUX=(permissive|disabled)")


def build(kind, out):
    r = subprocess.run([os.path.join(ROOT, "tools", f"build-agent-{kind}.sh")], capture_output=True, text=True, timeout=300,
                       env={**os.environ, "TWINAX_DIST": out})
    if r.returncode != 0:
        raise AssertionError(f"build-agent-{kind}.sh: {r.stderr[-1500:]}")
    return r.stdout.strip().splitlines()[-1]


class Packages(unittest.TestCase):
    """Each package carries the module and its helper and runs it: loaded before the recorder restarts, removed with the
    agent. Built into a folder of the test's own: dist/ (what the machines run) never changes."""

    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp()
        dist = os.path.join(ROOT, "dist")
        snap = lambda: {f: os.stat(os.path.join(dist, f)).st_mtime_ns for f in os.listdir(dist)} if os.path.isdir(dist) else {}
        before = snap()
        cls.pk = {"tar": build("tar", cls.out)}
        if shutil.which("dpkg-deb"):
            cls.pk["deb"] = build("deb", cls.out)
        if shutil.which("rpmbuild"):
            cls.pk["rpm"] = build("rpm", cls.out)
        cls.dist_kept = snap() == before

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out, ignore_errors=True)

    def test_dist_untouched(self):
        self.assertTrue(self.dist_kept, "a test build wrote into dist/")
        for p in self.pk.values():
            self.assertTrue(p.startswith(self.out + os.sep), p)

    def test_deb(self):
        if "deb" not in self.pk:
            self.skipTest("dpkg-deb not installed")
        listing = subprocess.run(["dpkg-deb", "--contents", self.pk["deb"]], capture_output=True, text=True).stdout
        self.assertRegex(listing, r"-rwxr-xr-x .* \./usr/lib/twinax-agent/twinax-selinux\n")
        self.assertIn("./usr/lib/twinax-agent/selinux/twinax_agent.cil", listing)
        post, prerm = read(os.path.join(AGENT, "debian", "postinst")), read(os.path.join(AGENT, "debian", "prerm"))
        # the command (its path may be quoted), not the sentence the failure message quotes further down
        run = re.search(r'^[^#\n]*twinax-selinux"? install', post, re.M)
        self.assertTrue(run)
        self.assertLess(run.start(), post.index("systemctl restart twinax-console.service"))
        self.assertIn("twinax-selinux remove", prerm.split("upgrade)")[0])                 # on remove, not on an upgrade

    def test_rpm(self):
        if "rpm" not in self.pk:
            self.skipTest("rpmbuild not installed")
        files = subprocess.run(["rpm", "-qlp", self.pk["rpm"]], capture_output=True, text=True).stdout.split()
        self.assertIn("/usr/lib/twinax-agent/twinax-selinux", files)
        self.assertIn("/usr/lib/twinax-agent/selinux/twinax_agent.cil", files)
        s = subprocess.run(["rpm", "-qp", "--scripts", self.pk["rpm"]], capture_output=True, text=True).stdout
        post = s.split("postinstall scriptlet")[1].split("preuninstall scriptlet")[0]
        preun = s.split("preuninstall scriptlet")[1].split("postuninstall scriptlet")[0]
        self.assertIn("sh /usr/lib/twinax-agent/rpm-post", post)          # the install step, shipped (posttrans runs it too)
        self.assertIn("/usr/lib/twinax-agent/rpm-post", files)
        post = subprocess.run(f"rpm2cpio '{self.pk['rpm']}' | cpio -i --quiet --to-stdout ./usr/lib/twinax-agent/rpm-post",
                              shell=True, capture_output=True, text=True).stdout
        self.assertLess(post.index("twinax-selinux install"), post.index("systemctl restart twinax-console.service"))
        self.assertIn("twinax-selinux remove", preun)
        self.assertLess(preun.index('if [ "$1" = 0 ]'), preun.index("twinax-selinux remove"))  # erase only, not an upgrade
        for part in s.split("scriptlet (using /bin/sh):")[1:]:
            body = re.split(r"\n\w+ scriptlet", part)[0]
            self.assertEqual(subprocess.run(["sh", "-n"], input=body, capture_output=True, text=True).returncode, 0, body)

    def test_tar(self):
        with tarfile.open(self.pk["tar"]) as t:
            names = t.getnames()
            top = names[0].split("/")[0]
            for f in ("files/usr/lib/twinax-agent/twinax-selinux", "files/usr/lib/twinax-agent/selinux/twinax_agent.cil", "scripts/hostdeps"):
                self.assertIn(f"{top}/{f}", names)
            self.assertEqual(t.extractfile(f"{top}/scripts/postinst").read().decode(), read(os.path.join(AGENT, "debian", "postinst")))
            install = t.extractfile(f"{top}/install.sh").read().decode()
            for f in ("install.sh", "uninstall.sh", "scripts/hostdeps", "scripts/postinst", "scripts/prerm"):
                self.assertEqual(subprocess.run(["sh", "-n"], input=t.extractfile(f"{top}/{f}").read().decode(),
                                                capture_output=True, text=True).returncode, 0, f)
        # item 2: its dependencies, in the .deb's order: the refusals and the agent's own, what the devices need (from the
        # unpacked files, while an installed agent still runs), the files, then configure (sixth review 12-06)
        steps = ['scripts/preinst" install', 'scripts/hostdeps"', "twinax_agent.py\" deps", 'mv -f "$(new "$f")" "$R$f"',
                 'scripts/postinst" configure']
        at = [install.index(s) for s in steps]
        self.assertEqual(at, sorted(at), install)
        # the one restart is postinst's, on the new files (full review 12-06, A14): never a second one here
        self.assertNotIn("systemctl restart twinax-agent.service", install)
        # A5: every file's mode is written in files.list at build time, and installed by it
        with tarfile.open(self.pk["tar"]) as t:
            lst = t.extractfile(f"{top}/files.list").read().decode().splitlines()
        self.assertTrue(lst and all(l.split("\t")[0] in ("644", "755") and l.split("\t")[1].startswith("/") for l in lst), lst[:3])
        self.assertIn("755\t/usr/sbin/twinax-agent", lst)
        self.assertIn("644\t/usr/lib/twinax-agent/twinax_agent.py", lst)
        self.assertNotIn('[ ! -x "$s" ]', install)

    def install_tar(self, root, active, state=None, private=False, flat=False):
        """The built tar's own install.sh, run into `root` (TWINAX_ROOT) with a systemctl that logs and says the agent is
        `active` or not (or prints `state`); the package manager steps (hostdeps, deps) are left out. `private`: unpacked
        as a person with umask 077 would (folders 0700, files 0600/0700). -> (rc, output, systemctl log lines)."""
        work = tempfile.mkdtemp(dir=self.out)
        with tarfile.open(self.pk["tar"]) as t:
            t.extractall(work, filter="data")
        d = os.path.join(work, os.listdir(work)[0])
        if flat:                                        # no file of the unpacked copy can be executed (A5)
            for top, dirs, files in os.walk(os.path.join(d, "files")):
                for f in files:
                    os.chmod(os.path.join(top, f), 0o600)
        if private:
            for top, dirs, files in os.walk(d):
                for f in files:
                    p = os.path.join(top, f)
                    os.chmod(p, 0o700 if os.access(p, os.X_OK) else 0o600)
                for x in dirs:
                    os.chmod(os.path.join(top, x), 0o700)
        with open(os.path.join(d, "scripts", "hostdeps"), "w") as f:
            f.write("exit 0\n")
        text = open(os.path.join(d, "install.sh")).read()
        with open(os.path.join(d, "install.sh"), "w") as f:
            f.write(text.split("# deps step: start\n", 1)[0] + text.split("# deps step: end\n", 1)[1])
        bin_, log = os.path.join(work, "bin"), os.path.join(work, "systemctl.log")
        os.makedirs(bin_)
        state = state or ("active" if active else "inactive")
        for name, body in (("systemctl", f'echo "$*" >> {log}\n[ "$1" = is-active ] && {{ echo {state}; exit {0 if state == "active" else 3}; }}\nexit 0'),
                           ("sysctl", '[ "$1" = -n ] && echo 0\nexit 0')):
            with open(os.path.join(bin_, name), "w") as f:
                f.write("#!/bin/sh\n" + body + "\n")
            os.chmod(os.path.join(bin_, name), 0o755)
        env = {**os.environ, "PATH": bin_ + ":" + os.environ["PATH"], "TWINAX_ROOT": root, "SELINUXFS": os.path.join(work, "no-selinux"),
               "TWINAX_EVE_ROOT": os.path.join(work, "no-eve")}
        r = subprocess.run(["sh", os.path.join(d, "install.sh")], env=env, capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr, open(log).read().splitlines() if os.path.exists(log) else []

    def test_an_update_through_the_tar_never_leaves_the_agent_down_and_runs_the_new_files(self):
        """Fifth and sixth reviews 12-06: an update kept the old agent running over the new files; then the fix stopped it
        before the copy, where a running console recorder ("Text file busy"), a full disk or a slow package manager left it
        down. Now nothing is stopped while files are copied, and the agent is restarted once at the end, whatever
        installed it before (no /usr/share/twinax-agent/prerm: a .deb or an .rpm)."""
        root = os.path.join(tempfile.mkdtemp(dir=self.out), "root")
        rc, out, calls = self.install_tar(root, active=False)                       # a first install
        self.assertEqual(rc, 0, out)
        self.assertNotIn("restart twinax-agent.service", calls)
        self.assertIn("enable --now twinax-agent.service", calls)
        listed = open(os.path.join(root, "usr", "share", "twinax-agent", "files.list")).read().split()
        busy = next(f for f in listed if os.access(os.path.join(root, f.lstrip("/")), os.X_OK))
        target = os.path.join(root, busy.lstrip("/"))
        new = open(target, "rb").read()
        shutil.rmtree(os.path.join(root, "usr", "share", "twinax-agent"))            # as if a .deb had installed it
        os.unlink(target)
        shutil.copy(shutil.which("sleep"), target)                                  # a program of the package, running
        proc = subprocess.Popen([target, "60"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        rc, out, calls = self.install_tar(root, active=True)                         # the update, the agent running
        self.assertEqual(rc, 0, out)
        self.assertEqual(open(target, "rb").read(), new)                             # replaced, not written into
        self.assertNotIn("stop twinax-agent.service", calls)
        self.assertEqual(calls.count("restart twinax-agent.service"), 1, calls)       # once, by postinst, on the new files
        # an install that fails half-way (seventh review 12-06: a full disk left files cut short under the running agent):
        # it says so, the agent was never stopped, and not one installed file changed
        def tree():
            out = {}
            for top, _, files in os.walk(root):
                for f in files:
                    p = os.path.join(top, f)
                    out[os.path.relpath(p, root)] = (open(p, "rb").read(), os.stat(p).st_mode)
            return out
        sel = os.path.join(root, "usr", "lib", "twinax-agent", "selinux")
        shutil.rmtree(sel)
        open(sel, "w").close()                       # a file where a folder must go: the first pass fails part-way
        before = tree()
        rc, out, calls = self.install_tar(root, active=True)
        self.assertNotEqual(rc, 0)
        self.assertIn("no installed file was changed", out)
        self.assertEqual([c for c in calls if "twinax-agent.service" in c and c.split()[0] in ("stop", "kill", "restart")], [], calls)
        self.assertEqual(tree(), before)

    def test_the_tar_never_changes_a_system_folder_and_works_where_sbin_is_a_link(self):
        """Seventh review 12-06: `cp -a files/. /` put the unpacked folders' owner and modes on /, /usr, ... (unpacked by a
        person with umask 077: / and /usr 0700, the machine dead for every other service), and stopped where /usr/sbin
        is a link to bin (Fedora, Arch), leaving files and no way to remove them."""
        root = os.path.join(tempfile.mkdtemp(dir=self.out), "root")
        os.makedirs(os.path.join(root, "usr", "bin"))
        os.chmod(root, 0o755)
        os.chmod(os.path.join(root, "usr"), 0o755)
        os.symlink("bin", os.path.join(root, "usr", "sbin"))
        rc, out, calls = self.install_tar(root, active=False, private=True)
        self.assertEqual(rc, 0, out)
        self.assertEqual((os.stat(root).st_mode & 0o777, os.stat(os.path.join(root, "usr")).st_mode & 0o777), (0o755, 0o755))
        self.assertTrue(os.path.islink(os.path.join(root, "usr", "sbin")))
        self.assertEqual(os.stat(os.path.join(root, "usr", "bin", "twinax-agent")).st_mode & 0o777, 0o755)
        self.assertEqual(os.stat(os.path.join(root, "usr", "lib", "twinax-agent", "twinax_agent.py")).st_mode & 0o777, 0o644)
        self.assertEqual(os.stat(os.path.join(root, "usr", "lib", "twinax-agent")).st_mode & 0o777, 0o755)
        left = [f for top, _, fs in os.walk(root) for f in fs if f.startswith(".twinax-new.")]
        self.assertEqual(left, [])

    def test_an_agent_between_two_of_its_restarts_is_restarted_on_the_new_files(self):
        """Seventh review 12-06, item 5: a crash-looping agent ("activating" during RestartSec) was not counted as
        running: its own restart during the copy could load old and new files mixed, and nothing restarted it after."""
        root = os.path.join(tempfile.mkdtemp(dir=self.out), "root")
        self.assertEqual(self.install_tar(root, active=False)[0], 0)
        rc, out, calls = self.install_tar(root, active=False, state="activating")
        self.assertEqual(rc, 0, out)
        self.assertEqual(calls.count("restart twinax-agent.service"), 1, calls)

    def test_modes_come_from_the_list_not_from_the_unpacked_copy(self):
        """Full review 12-06, A5: modes read with `test -x` from the unpacked copy were wrong where that copy cannot be
        executed (a noexec /tmp, a person's umask): here every unpacked file is 0600, and the installed modes are still
        the list's."""
        root = os.path.join(tempfile.mkdtemp(dir=self.out), "root")
        rc, out, _ = self.install_tar(root, active=False, flat=True)
        self.assertEqual(rc, 0, out)
        for line in open(os.path.join(root, "usr/share/twinax-agent/files.list")).read().splitlines():
            mode, path = line.split("\t")
            self.assertEqual(oct(os.stat(os.path.join(root, path.lstrip("/"))).st_mode & 0o777)[2:], mode, path)

    def test_needrestart_never_restarts_a_device_and_the_removal_takes_its_rule(self):
        """Full review 12-06, A2: needrestart, after a library update, could restart the lab devices' units."""
        root = os.path.join(tempfile.mkdtemp(dir=self.out), "root")
        os.makedirs(os.path.join(root, "etc", "needrestart"))
        self.assertEqual(self.install_tar(root, active=False)[0], 0)
        rule = os.path.join(root, "etc/needrestart/conf.d/twinax-agent.conf")
        self.assertIn("override_rc", read(rule))
        self.assertIn(r"^(twinax|twinax)[0-9A-Za-z_.@-]*\.(service|scope)$", read(rule))   # every twinax unit (review of the fixes, 1)
        fake = os.path.join(root, "..", "fakebin")                    # never this machine's systemctl or sysctl
        os.makedirs(fake)
        for n in ("systemctl", "sysctl", "ufw"):
            stub(fake, n, "#!/bin/sh\nexit 0\n")
        r = subprocess.run(["sh", os.path.join(AGENT, "debian", "postrm"), "remove"], capture_output=True, text=True, timeout=30,
                           env={**os.environ, "TWINAX_ROOT": root, "PATH": fake + ":" + os.environ["PATH"]})
        self.assertFalse(os.path.exists(rule), r.stderr)

    def test_an_update_removes_what_the_new_version_no_longer_has(self):
        """A18: files of the older version the new one does not list stayed (an old module imported by name)."""
        root = os.path.join(tempfile.mkdtemp(dir=self.out), "root")
        self.assertEqual(self.install_tar(root, active=False)[0], 0)
        lst = os.path.join(root, "usr/share/twinax-agent/files.list")
        gone = os.path.join(root, "usr/lib/twinax-agent/gone_module.py")
        open(gone, "w").close()
        os.makedirs(os.path.join(root, "usr/lib/twinax-agent/__pycache__"))
        with open(lst, "a") as f:
            f.write("/usr/lib/twinax-agent/gone_module.py\n")                 # an older list line (no mode)
        self.assertEqual(self.install_tar(root, active=True)[0], 0)
        self.assertFalse(os.path.exists(gone))
        self.assertFalse(os.path.exists(os.path.join(root, "usr/lib/twinax-agent/__pycache__")))
        self.assertTrue(os.path.exists(os.path.join(root, "usr/lib/twinax-agent/twinax_agent.py")))


# ------------------------------------------------------------------------------------------- item 2: the tar's dependencies
class TwinaxPython(unittest.TestCase):
    """Full review 12-06, A10: the agent and the server run on the newest python 3.10+ here, whatever python3 is."""

    def test_the_newest_versioned_python_runs_and_none_is_said(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for n in ("python3.9", "python3.10", "python3.12", "python3.12-config", "python3.13m"):
            stub(d, n, f'#!/bin/sh\necho {n} "$@"\n')
        np = os.path.join(AGENT, "twinax-python")
        r = subprocess.run(["/bin/sh", np, "x.py", "a"], env={"PATH": d, "TWINAX_PY_DIRS": d}, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.strip(), "python3.12 x.py a", r.stderr)
        e = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, e, True)
        stub(e, "python3", '#!/bin/sh\n[ "$1" = -V ] && echo "Python 3.9.18"; exit 1\n')
        links(e, ("sh",))
        r = subprocess.run(["/bin/sh", np, "x.py"], env={"PATH": e, "TWINAX_PY_DIRS": e}, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("python 3.10 or newer", r.stderr)
        self.assertIn("Python 3.9.18", r.stderr)


class HostDeps(unittest.TestCase):
    """hostdeps with a stub package manager that 'installs' a command by putting a stub of it on PATH."""
    ALL = ("python3", "ip", "openssl", "ping", "sysctl")

    def setUp(self):
        self.bin = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.bin, True)
        self.log = os.path.join(self.bin, ".calls")

    def have(self, *cmds, python_ok=True):
        for c in cmds:
            if c == "python3":
                stub(self.bin, c, f"#!/bin/sh\n[ \"$1\" = -V ] && echo 'Python 3.6.8' && exit 0\nexit {0 if python_ok else 1}\n")
            else:
                stub(self.bin, c, "#!/bin/sh\nexit 0\n")

    def pm(self, name, works=True):
        """A package manager: logs its arguments; when it works, every command its packages bring appears."""
        brings = {"python3": "python3", "python": "python3", **{f"python3.{v}": f"python3.{v}" for v in range(10, 15)}, "iproute": "ip", "iproute2": "ip", "openssl": "openssl",
                  "iputils": "ping", "iputils-ping": "ping", "procps": "sysctl", "procps-ng": "sysctl"}
        stub(self.bin, name, f"""#!{sys.executable}
import os, sys
if {name!r} == "zypper" and not int(os.environ.get("ZYPP_LOCK_TIMEOUT") or 0):
    sys.exit("System management is locked by the application with pid 1 (zypper).")      # Leap 15.6, beside a running one
open({self.log!r}, "a").write({name!r} + " " + " ".join(sys.argv[1:]) + "\\n")
if not {works!r}:
    sys.exit(100)
for a in sys.argv[1:]:
    c = {brings!r}.get(a)
    if c:
        p = os.path.join({self.bin!r}, c)
        open(p, "w").write("#!/bin/sh\\nexit 0\\n"); os.chmod(p, 0o755)
""")

    def run_it(self):
        # TWINAX_PY_DIRS: the versioned pythons are looked for in the test's folder only, never this machine's /usr/bin
        return subprocess.run(["/bin/sh", HOSTDEPS], env={"PATH": self.bin, "TWINAX_PY_DIRS": self.bin}, capture_output=True,
                              text=True, timeout=60)

    def calls(self):
        return read(self.log).splitlines() if os.path.exists(self.log) else []

    def test_dnf_family(self):
        self.have("python3", "openssl", "sysctl"); self.pm("dnf")
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls(), ["dnf install -y -q iproute iputils"])

    def test_apt_family_refreshes_its_index_first(self):
        self.have("python3"); self.pm("apt-get")
        self.assertEqual(self.run_it().returncode, 0)
        self.assertEqual(self.calls(), ["apt-get update -q",
                                        "apt-get install -y -q --no-install-recommends iproute2 openssl iputils-ping procps"])

    def test_zypper_and_pacman_names(self):
        self.have("openssl", "sysctl", "ping"); self.pm("zypper")
        self.assertEqual(self.run_it().returncode, 0)
        self.assertEqual(self.calls(), ["zypper -n -q install python3 iproute2"])
        os.remove(os.path.join(self.bin, "zypper")); os.remove(os.path.join(self.bin, "python3")); os.remove(self.log)
        self.pm("pacman")
        self.assertEqual(self.run_it().returncode, 0)
        self.assertEqual(self.calls(), ["pacman -S --needed --noconfirm python"])

    def test_nothing_missing_installs_nothing(self):
        self.have(*self.ALL); self.pm("dnf")
        self.assertEqual(self.run_it().returncode, 0)
        self.assertEqual(self.calls(), [])

    def test_what_cannot_be_installed_is_said(self):
        self.have("python3", "ip", "openssl", "sysctl"); self.pm("dnf", works=False)
        r = self.run_it()
        self.assertEqual(r.returncode, 1)
        self.assertIn("twinax-agent needs: ping", r.stderr)
        self.assertIn("dnf could not install it (package: iputils)", r.stderr)

    def test_no_known_package_manager_is_said(self):
        self.have("python3", "ip")
        r = self.run_it()
        self.assertEqual(r.returncode, 1)
        self.assertIn("twinax-agent needs: openssl ping sysctl", r.stderr)
        self.assertIn("no package manager known here", r.stderr)

    def test_an_old_python_is_said(self):
        self.have(*self.ALL, python_ok=False)
        r = self.run_it()
        self.assertEqual(r.returncode, 1)
        self.assertIn("python 3.10 or newer", r.stderr)
        self.assertIn("Python 3.6.8", r.stderr)

    def test_an_old_python3_gets_a_newer_one_beside_it(self):
        """Full review 12-06, A10: a machine whose python3 is older (RHEL 9: 3.9) gets python3.1x beside it, the newest its
        package manager has; its own python3 stays."""
        self.have(*self.ALL, python_ok=False)
        self.pm("dnf")
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls(), ["dnf install -y -q python3.14"])
        self.assertTrue(os.path.exists(os.path.join(self.bin, "python3.14")))


class DeviceDepsSummary(unittest.TestCase):
    """The install's last word on what the devices need: what was installed, and each thing that was not, with what to do."""

    @classmethod
    def setUpClass(cls):
        out = tempfile.mkdtemp()
        try:
            with tarfile.open(build("tar", out)) as t:
                top = t.getnames()[0].split("/")[0]
                install = t.extractfile(f"{top}/install.sh").read().decode()
        finally:
            shutil.rmtree(out, ignore_errors=True)
        cls.snippet = install.split("<<'PY'", 1)[1].split("\n", 1)[1].split("\nPY\n", 1)[0]

    def say(self, result):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "deps.json")
        if result is not None:
            with open(p, "w") as f:
                json.dump(result, f)
        return subprocess.run([sys.executable, "-", p], input=self.snippet, capture_output=True, text=True).stdout

    def test_installed_and_not(self):
        out = self.say({"installed": ["qemu-kvm", "crun"], "not_offered": ["IOL devices (32-bit loader and libgcc_s): glibc.i686 not offered by fedora 45"],
                        "failed": ["rsync: No match for argument"]})
        self.assertIn("installed: qemu-kvm, crun", out)
        self.assertIn("NOT INSTALLED: IOL devices", out)
        self.assertIn("NOT INSTALLED: rsync", out)
        self.assertIn("then run: twinax-agent deps", out)

    def test_all_there(self):
        self.assertIn("everything was already here", self.say({"installed": [], "not_offered": [], "failed": []}))

    def test_the_step_did_not_run(self):
        out = self.say(None)
        self.assertIn("NOT INSTALLED: the step did not run", out)


if __name__ == "__main__":
    unittest.main()

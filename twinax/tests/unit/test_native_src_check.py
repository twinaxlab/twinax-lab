"""Fault 37: the package scripts took an outdated recorder binary without a word. tools/build-native.sh writes a hash of
twinax/native/console (src/, Cargo.toml, Cargo.lock: tools/native-src-hash.py) into the rows of the helpers built from
it, and every package script (agent deb, tar, rpm; the server's payload) refuses when that hash is missing or not the
source's of today. All of it runs on a temp copy with stand-in binaries and its own small manifest: nothing here depends
on the binary in the tree."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
TOOLS = os.path.join(TREE, "tools")
REBUILD = "rebuild it with tools/build-native.sh"
CRATE_ROWS = ("x86_64/twinax-console", "x86_64/twinax-iol", "x86_64/twinax-units")


def write(p, text, mode=0o644):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)
    os.chmod(p, mode)


def rows(path):
    with open(path) as f:
        return {c[0]: c for c in (l.split("\t") for l in f.read().splitlines()[1:])}


class NativeSourceCheck(unittest.TestCase):
    def setUp(self):
        self.t = t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        for f in ("build-agent-deb.sh", "build-agent-tar.sh", "build-agent-rpm.sh", "agent-docs.sh", "agent-needrestart.conf",
                  "build-native.sh", "crate-licenses.py", "native-src-hash.py", "build-master/payload.sh"):
            if os.path.exists(os.path.join(TOOLS, f)):                       # the helper comes with the fix
                os.makedirs(os.path.dirname(os.path.join(t, "tools", f)), exist_ok=True)
                shutil.copy(os.path.join(TOOLS, f), os.path.join(t, "tools", f))
        for d in ("agent-selinux", "agent-tar", "musl"):
            os.symlink(os.path.join(TOOLS, d), os.path.join(t, "tools", d))
        self.E = E = os.path.join(t, "twinax")
        shutil.copytree(os.path.join(TREE, "twinax", "agent"), os.path.join(E, "agent"),
                        ignore=shutil.ignore_patterns("bin", "__pycache__"))
        for e in ("bpf", "LICENSE", "NOTICE"):
            os.symlink(os.path.join(TREE, "twinax", e), os.path.join(E, e))
        self.C = C = os.path.join(E, "native", "console")       # a small crate of its own: only its bytes matter here
        write(os.path.join(C, "Cargo.toml"), '[package]\nname = "twinax-console"\nversion = "0.3.0"\nedition = "2021"\n')
        write(os.path.join(C, "Cargo.lock"), 'version = 3\n\n[[package]]\nname = "twinax-console"\nversion = "0.3.0"\n')
        write(os.path.join(C, "src", "main.rs"), "fn main() {}\n")
        write(os.path.join(C, "src", "rec", "index.rs"), "pub fn save() {}\n")
        self.B = B = os.path.join(E, "agent", "bin")
        write(os.path.join(B, "bpf", "twinax_cable.o"), "stand-in eBPF object\n")
        write(os.path.join(B, "x86_64", "vpcs"), "stand-in vpcs\n", 0o755)
        write(os.path.join(B, "VPCS-COPYING"), "stand-in BSD-2-Clause text\n")
        vpcs = hashlib.sha256(b"stand-in vpcs\n").hexdigest()
        write(os.path.join(B, "BUILD-MANIFEST.tsv"), f"binary\tsha256\tsource\ttoolchain\nx86_64/vpcs\t{vpcs}\tVPCS 0.8.5\talpine\n")
        os.makedirs(os.path.join(E, "bin"))
        self.out = os.path.join(t, "dist")

    def native(self):
        """tools/build-native.sh with a stand-in cargo and rustup, and a PATH without podman or docker (VPCS stays)."""
        fb = os.path.join(self.t, "fakebin")
        os.makedirs(fb)
        for c in ("sh", "dirname", "id", "strings", "grep", "sha256sum", "cut", "sed", "head", "install", "rm", "python3",
                  "mv", "tail", "mkdir", "cat"):
            p = shutil.which(c)
            if not p:
                self.skipTest(f"{c} is not on this machine")
            os.symlink(p, os.path.join(fb, c))
        write(os.path.join(fb, "cargo"), '#!/bin/sh\n[ "$1" = --version ] && { echo "cargo 1.0.0 (stand-in)"; exit 0; }\n'
              'while [ $# -gt 0 ]; do case "$1" in --target) T=$2; shift;; --bin) B=$2; shift;; esac; shift; done\n'
              'mkdir -p "target/$T/release" && cat src/main.rs > "target/$T/release/$B" && echo "$B" >> "target/$T/release/$B"\n', 0o755)
        write(os.path.join(fb, "rustup"), "#!/bin/sh\necho x86_64-unknown-linux-musl\n", 0o755)
        r = subprocess.run(["sh", os.path.join(self.t, "tools", "build-native.sh")], capture_output=True, text=True, timeout=60,
                           env={"PATH": fb, "HOME": self.t, "CARGO_HOME": os.path.join(self.t, "cargo"),
                                "RUSTUP_HOME": os.path.join(self.t, "rustup")})
        self.assertEqual(r.returncode, 0, r.stderr)

    def build(self, kind, *args):
        if kind == "payload":
            cmd = ["sh", os.path.join(self.t, "tools", "build-master", "payload.sh"), os.path.join(self.t, "p"), "/lib/systemd"]
        else:
            tool = {"deb": "dpkg-deb", "rpm": "rpmbuild"}.get(kind)
            if tool and not shutil.which(tool):
                return None
            cmd = ["sh", os.path.join(self.t, "tools", f"build-agent-{kind}.sh"), *args]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                              env={**os.environ, "TWINAX_DIST": self.out, "TWINAX_APP_BUILT": "1"})

    def refused(self, why, kinds=("tar", "deb", "rpm", "payload")):
        for kind in kinds:
            r = self.build(kind)
            if r is None:
                continue
            with self.subTest(why=why, kind=kind):
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn(REBUILD, r.stderr)
                self.assertRegex(r.stderr, r"x86_64/twinax-(console|iol|units|term)")
                self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)     # one plain sentence
        self.assertFalse(os.path.isdir(self.out) and os.listdir(self.out), "a package was built")

    def test_same_source_is_built_and_each_row_holds_its_source_hash(self):
        self.native()
        for bindir, names in ((self.B, CRATE_ROWS), (os.path.join(self.E, "bin"), ("x86_64/twinax-term",))):
            got = rows(os.path.join(bindir, "BUILD-MANIFEST.tsv"))
            for n in names:
                self.assertEqual(len(got[n]), 5, got[n])
                self.assertRegex(got[n][4], r"^[0-9a-f]{64}$")
            self.assertEqual(len(got.get("x86_64/vpcs", [None] * 4)), 4)       # a row not built from the crate has none
        for kind in ("tar", "deb", "rpm"):
            r = self.build(kind)
            if r is not None:
                self.assertEqual(r.returncode, 0, f"{kind}: {r.stderr[-1500:]}")
        r = self.build("payload")                                 # the copy holds no server: it stops later, never on the hash
        self.assertNotIn(REBUILD, r.stderr)
        self.assertIn("missing in twinax/", r.stderr)

    def test_changed_source_is_refused(self):
        self.native()
        for rel, more in (("src/main.rs", "// one more line\n"), ("src/rec/index.rs", "\n"), ("Cargo.toml", "\n"),
                          ("Cargo.lock", "\n"), ("src/rec/new.rs", "pub fn x() {}\n")):
            p = os.path.join(self.C, rel)
            before = open(p).read() if os.path.exists(p) else None
            with open(p, "a") as f:
                f.write(more)
            self.refused(rel)
            if before is None:
                os.remove(p)
            else:
                write(p, before)
        for kind in ("tar",):                                     # put back as it was: built again
            self.assertEqual(self.build(kind).returncode, 0)

    def test_an_older_binary_under_todays_manifest_is_refused_and_an_editors_leftover_is_no_source(self):
        self.native()
        write(os.path.join(self.C, "src", ".main.rs.swp"), "x")
        write(os.path.join(self.C, "src", "main.rs~"), "x")
        write(os.path.join(self.C, "src", "main.rs.orig"), "x")
        r = self.build("tar")
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        shutil.rmtree(self.out)
        p = os.path.join(self.B, "x86_64", "twinax-console")
        with open(p, "ab") as f:
            f.write(b"an older one\n")
        self.refused("another binary")
        os.remove(p)
        self.refused("no binary")

    def test_missing_hash_is_refused(self):
        self.native()
        for bindir, name, kinds in ((self.B, "x86_64/twinax-iol", ("tar", "deb", "rpm", "payload")),
                                    (os.path.join(self.E, "bin"), "x86_64/twinax-term", ("payload",))):   # only the server ships it
            m = os.path.join(bindir, "BUILD-MANIFEST.tsv")
            keep = open(m).read()
            write(m, "\n".join("\t".join(l.split("\t")[:4]) if l.startswith(name + "\t") else l for l in keep.splitlines()) + "\n")
            self.refused(f"{name}: no hash", kinds)
            write(m, keep)
        m = os.path.join(self.B, "BUILD-MANIFEST.tsv")             # a row gone, or no manifest at all
        keep = open(m).read()
        write(m, "".join(l for l in keep.splitlines(True) if not l.startswith("x86_64/twinax-units\t")))
        self.refused("no row")
        os.remove(m)
        self.refused("no manifest")

    @unittest.skipUnless(shutil.which("dpkg-deb") and shutil.which("rpmbuild"), "dpkg-deb or rpmbuild not on this machine")
    def test_an_rpm_repackaged_from_a_deb_is_not_judged_by_todays_source(self):
        self.native()
        deb = self.build("deb")
        self.assertEqual(deb.returncode, 0, deb.stderr)
        with open(os.path.join(self.C, "src", "main.rs"), "a") as f:
            f.write("// changed after the .deb was built\n")
        r = self.build("rpm", deb.stdout.strip().splitlines()[-1])
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])

    def test_the_hash_is_the_same_on_any_machine_and_follows_every_source_file(self):
        helper = os.path.join(self.t, "tools", "native-src-hash.py")
        h = lambda root: subprocess.run(["python3", os.path.join(root, "tools", "native-src-hash.py")], capture_output=True,
                                        text=True, env={**os.environ, "LC_ALL": "C"}).stdout.strip()
        first = h(self.t)
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        other = os.path.join(self.t, "elsewhere", "copy")         # another folder, files made in another order, other times
        os.makedirs(os.path.join(other, "tools"))
        shutil.copy(helper, os.path.join(other, "tools"))
        oc = os.path.join(other, "twinax", "native", "console")
        for rel in ("src/rec/index.rs", "Cargo.lock", "src/main.rs", "Cargo.toml"):
            write(os.path.join(oc, rel), open(os.path.join(self.C, rel)).read())
            os.utime(os.path.join(oc, rel), (1, 1))
        os.makedirs(os.path.join(oc, "target"))                   # build output and tests are not the binary's source
        write(os.path.join(oc, "target", "x"), "x")
        write(os.path.join(oc, "tests", "t.rs"), "x")
        self.assertEqual(h(other), first)
        os.rename(os.path.join(oc, "src", "rec", "index.rs"), os.path.join(oc, "src", "rec", "index2.rs"))
        self.assertNotEqual(h(other), first)                      # a renamed file is another source
        os.chmod(os.path.join(oc, "src", "main.rs"), 0)
        r = subprocess.run(["python3", os.path.join(other, "tools", "native-src-hash.py")], capture_output=True, text=True)
        if os.geteuid() != 0:                                     # root reads it anyway
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(r.stdout, "")                        # never a hash of part of the source



if __name__ == "__main__":
    unittest.main()

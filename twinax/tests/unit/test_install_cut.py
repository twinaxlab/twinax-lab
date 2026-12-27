"""Audit 9 (M row 3): install.sh copied the new code over the old file by file, so a kill or a power cut in the middle left
/opt/twinax half old and half new and the service ended at its first import. The code folder is now built beside the old one
and put in place by one exchange of the two folders: the old code whole or the new whole, whatever the instant.

The real lines of install.sh between its two `[the code folder]` marks run here in temporary folders (never install.sh
itself), killed with SIGKILL before each command in turn."""
import os, re, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(__file__)
TWINAX = os.path.abspath(os.path.join(HERE, "..", ".."))
SRC = open(os.path.join(TWINAX, "install.sh")).read()
BLOCK = re.search(r"(?ms)^# \[the code folder: begin\][^\n]*\n(.*?)^# \[the code folder: end\]", SRC).group(1)

FILES = ["a.py", "twinax.py", "agent/twinax-python", "agent/host.py", "eveapi/e.py", "labyaml/l.py", "movein/m.py", "webfront/w.py",
         "devices/d.yaml", "devices/tested.json", "twinax.service", "www/app/index.html", "www/vendor/x.js", "bin/x86_64/tool", "agent/bin/x86_64/helper",
         "catalogue/c.json", "devtypes/t.json", "symbols/twinax-a.svg", "cli/twinax", "codeswap.py"]


def payload(root, version, assets):
    for rel in FILES + [f"www/app/assets/{a}" for a in assets]:
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if rel == "codeswap.py" and os.path.exists(os.path.join(TWINAX, rel)):     # the real helper: install.sh runs it from the payload
            shutil.copy(os.path.join(TWINAX, rel), p)
        else:
            with open(p, "w") as f:
                f.write(f"{version} {rel}\n")


def run(t, s, cut=0, kill=True):
    """The block, with the folders pointed into t. -> (return code, commands run)."""
    script = os.path.join(t, "run.sh")
    with open(script, "w") as f:
        f.write(f'''set -e
S={s}; O={t}/opt/twinax; D={t}/data; UNITS={t}/units; OLD={t}/none; FRESH=0; PYF="$S/agent/twinax-python"
py() {{ python3 "$@"; }}
systemctl() {{ :; }}
CMDS=0; CUT={cut}
set -T
trap 'CMDS=$((CMDS+1)); if [ "$CMDS" = "$CUT" ]; then kill -9 $$; fi' DEBUG
{BLOCK}
trap - DEBUG
echo "$CMDS" > {t}/count
''')
    p = subprocess.run(["bash", script], capture_output=True, text=True)
    try:
        with open(os.path.join(t, "count")) as f:
            n = int(f.read())
    except OSError:
        n = 0
    return p.returncode, n, p.stderr


def kinds(o):
    """Which release each of the code folder's files is from (the admin's own logo is not one)."""
    got = {}
    for root, _, names in os.walk(o):
        if os.path.relpath(root, o).startswith(os.path.join("www", "brand")):
            continue
        for n in names:
            if n == "codeswap.py":                                # the real helper, the same in both releases here
                continue
            with open(os.path.join(root, n)) as f:
                got[os.path.relpath(os.path.join(root, n), o)] = f.read().split(" ", 1)[0]
    return got


class Cut(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, ignore_errors=True)
        self.old, self.new = os.path.join(self.t, "old"), os.path.join(self.t, "new")
        payload(self.old, "old", ["old.js"])
        payload(self.new, "new", ["new.js"])
        # files the new release no longer has (12-27: tlspipe.py had moved into agent/; the old one stayed, was imported first, and
        # the shell of a container answered an error)
        for rel in ("gone.py", "agent/gone.py", "webfront/gone.py", "devices/gone.yaml", "devtypes/gone.json", "catalogue/gone.json"):
            with open(os.path.join(self.old, rel), "w") as f:
                f.write(f"old {rel}\n")
        os.makedirs(os.path.join(self.t, "units"))

    def fresh_old(self):
        o, kept = os.path.join(self.t, "opt", "twinax"), os.path.join(self.t, "was")
        shutil.rmtree(os.path.join(self.t, "opt"), ignore_errors=True)
        if not os.path.exists(kept):
            os.makedirs(os.path.join(o, "www", "brand"))
            run(self.t, self.old)                                # the release that is installed: made by the same lines
            with open(os.path.join(o, "www", "brand", "logo.png"), "w") as f:
                f.write("mine 1\n")                              # the admin's own: no payload has it
            shutil.copytree(o, kept, symlinks=True)
        else:
            shutil.copytree(kept, o, symlinks=True)
        return o

    def test_a_cut_at_any_command_leaves_the_old_code_whole_or_the_new_and_the_next_install_finishes(self):
        o = self.fresh_old()
        self.assertEqual(set(kinds(o).values()), {"old"})
        code, total, err = run(self.t, self.new)                 # the whole run: how many commands there are to cut at
        self.assertEqual(code, 0, err)
        self.assertEqual(set(kinds(o).values()), {"new"})
        self.assertGreater(total, 50)
        def logo():
            with open(os.path.join(o, "www", "brand", "logo.png")) as f:
                return f.read()
        # every third command, and every one of the last twelve (the exchange and what follows it)
        cuts = sorted(set(range(1, total + 1, 3)) | set(range(max(1, total - 12), total + 1)))
        mixed = []
        for cut in cuts:
            o = self.fresh_old()
            code, _, _ = run(self.t, self.new, cut=cut)
            self.assertEqual(code, -9, f"cut {cut}: the run was not killed")
            have = set(kinds(o).values())
            if len(have) != 1:
                mixed.append((cut, sorted(have)))
            self.assertEqual(logo(), "mine 1\n", f"cut {cut}: the admin's logo")
            if cut % 9 == 1 or cut > total - 12:                 # the next install, from whatever the cut left
                code, _, err = run(self.t, self.new)
                self.assertEqual(code, 0, f"cut {cut}: {err}")
                self.assertEqual(set(kinds(o).values()), {"new"}, f"cut {cut}")
                self.assertEqual(logo(), "mine 1\n", f"cut {cut} then install")
                self.assertFalse(os.path.exists(o + ".new"), f"cut {cut}: a folder is left beside the code")
        self.assertEqual(mixed, [], f"{len(mixed)} of {len(cuts)} cuts (of {total} commands) left a mix of old and new files, "
                                    f"first at {mixed[:1]}")

    def test_a_step_that_fails_leaves_no_second_copy_of_the_code(self):
        """Duet V-13: on a full disk it held the last free bytes, and the way back failed for want of them."""
        line = next(l for l in SRC.splitlines() if l.startswith("trap ") and l.endswith(" EXIT"))
        for at in ("building", "copying"):                       # cp itself ran out of room: O still names the code (reader, 3)
            o = os.path.join(self.t, "code")
            for d in (o, o + ".new"):
                os.makedirs(d, exist_ok=True)
            script = f"systemctl() {{ :; }}\nUNITS={self.t}/none; REAL={o}; O={o}{'.new' if at == 'building' else ''}\n{line}\nfalse || exit 1\n"
            self.assertEqual(subprocess.run(["bash", "-c", script], capture_output=True).returncode, 1)
            self.assertEqual((os.path.isdir(o), os.path.isdir(o + ".new")), (True, False), at)

    def test_a_code_folder_that_cannot_be_exchanged_is_still_installed_in_place(self):
        """A link (the admin's own place for the code) is never swapped for a folder: the copy goes into it, as it always did."""
        real = os.path.join(self.t, "elsewhere")
        os.makedirs(os.path.join(real, "www"))
        os.makedirs(os.path.join(self.t, "opt"))
        os.symlink(real, os.path.join(self.t, "opt", "twinax"))
        code, _, err = run(self.t, self.new)
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.islink(os.path.join(self.t, "opt", "twinax")))
        self.assertEqual(set(kinds(real).values()), {"new"})
        self.assertFalse(os.path.exists(os.path.join(self.t, "opt", "twinax.new")))
        self.assertIn("is not a plain folder", err)

    def test_the_helper_says_why_a_folder_cannot_change_places(self):
        sys.path.insert(0, TWINAX)
        import codeswap
        d = os.path.join(self.t, "plain")
        os.makedirs(d)
        self.assertEqual(codeswap.why_not(d), "")
        self.assertEqual(os.listdir(self.t).count("plain"), 1)
        self.assertEqual([n for n in os.listdir(self.t) if n.startswith(".swap-")], [])      # its probe folders are gone
        self.assertIn("not a plain folder", codeswap.why_not(os.path.join(self.t, "missing")))
        self.assertIn("mount point", codeswap.why_not("/proc"))

    def test_a_bind_mount_of_the_same_disk_or_a_mount_inside_the_folder_is_never_exchanged(self):
        """os.path.ismount compares devices: a bind mount of a folder of the same disk (fstab `/data/twinax /opt/twinax none
        bind`) is not one to it, and the exchange then fails on the mount point (EBUSY) at every install (reader of 9). The
        kernel's own list of mounts is read (a stand-in here: a bind mount needs root)."""
        sys.path.insert(0, TWINAX)
        import codeswap
        was = getattr(codeswap, "MOUNTINFO", None)
        self.addCleanup(setattr, codeswap, "MOUNTINFO", was)
        d = os.path.join(os.path.realpath(self.t), "code dir")      # the kernel lists real paths
        os.makedirs(os.path.join(d, "www", "brand"))
        info = os.path.join(self.t, "mountinfo")

        def mounts(*points):
            with open(info, "w") as f:
                f.write("22 1 8:2 / / rw,relatime shared:1 - xfs /dev/sda2 rw\n")
                for i, p in enumerate(points):
                    p = p.replace("\\", "\\134").replace(" ", "\\040")         # the kernel's escapes
                    f.write(f"{30 + i} 22 8:2 /data/twinax {p} rw,relatime shared:1 - xfs /dev/sda2 rw\n")
            codeswap.MOUNTINFO = info

        mounts()
        self.assertEqual(codeswap.why_not(d), "")
        mounts(d)                                                    # the folder itself, same device as its parent
        self.assertIn("mount point", codeswap.why_not(d))
        mounts(os.path.join(d, "www", "brand"))                      # a disk inside: it would move with the old tree, then rm -rf
        self.assertIn("mount point", codeswap.why_not(d))
        mounts(d + "2")                                              # a sibling whose name starts the same is not inside
        self.assertEqual(codeswap.why_not(d), "")
        codeswap.MOUNTINFO = os.path.join(self.t, "missing")         # the list cannot be read: in place, as before
        self.assertNotEqual(codeswap.why_not(d), "")
        self.assertEqual([n for n in os.listdir(self.t) if n.startswith(".swap-")], [])


if __name__ == "__main__":
    unittest.main()

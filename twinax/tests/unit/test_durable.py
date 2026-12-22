"""LF-12: nothing a power cut can empty. durable.py makes every rename durable once imported; a file written in place
goes through durable.write, or is listed in durable_writers.txt with why it need not survive a cut."""
import ast, errno, filecmp, os, re, shutil, stat, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))           # twinax/
sys.path.insert(0, ROOT)
import durable                                                    # noqa: E402

LIST = os.path.join(HERE, "durable_writers.txt")
SKIP_DIRS = ("tests", "app", "__pycache__", "native", "www", "bpf")


def direct_writers(root=ROOT):
    """file:function:path-expression of every open(..., "w"/"a"...) in a function that neither renames nor uses durable."""
    out = set()
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for f in fn:
            if not f.endswith(".py"):
                continue
            p = os.path.join(dp, f)
            with open(p, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for fnode in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))]:
                body = ast.unparse(fnode)
                if any(k in body for k in ("os.replace(", "os.rename(", "os.link(", "durable.write(", "durable.replace(",
                                           "shutil.move(", "_made(", "onewriter.publish(")):
                    continue
                for c in ast.walk(fnode):
                    if (isinstance(c, ast.Call) and getattr(c.func, "id", None) == "open" and len(c.args) >= 2
                            and isinstance(c.args[1], ast.Constant) and str(c.args[1].value)[:1] in "wa"):
                        name = getattr(fnode, "name", "<lambda>")
                        out.add(f"{os.path.relpath(p, root)}:{name}:{ast.unparse(c.args[0])}")
    return out


def reviewed():
    with open(LIST, encoding="utf-8") as f:
        rows = [l.rstrip("\n") for l in f if l.strip() and not l.startswith("#")]
    return {r.split("\t")[0]: r.split("\t")[1] if "\t" in r else "" for r in rows}


class TheWriters(unittest.TestCase):
    def test_every_direct_writer_is_durable_or_listed_with_why(self):
        found, ok = direct_writers(), reviewed()
        new = sorted(found - set(ok))
        self.assertEqual(new, [], "a file written in place: use durable.write (a setting, a state, a user's file), or add it "
                                  "to tests/unit/durable_writers.txt with why a power cut may empty it (a log, /run, /proc...)")
        self.assertEqual([k for k, why in ok.items() if not why.strip()], [], "every listed writer says why")

    def test_the_list_holds_no_writer_that_is_gone(self):
        self.assertEqual(sorted(set(reviewed()) - direct_writers()), [], "drop these lines from durable_writers.txt")

    def test_every_permanent_firewalld_change_syncs_the_zone_files(self):
        """firewalld 2.5 rewrites a zone file in place with no fsync: twinax syncs the folder after each permanent change."""
        seen = []
        for dp, dn, fn in os.walk(ROOT):
            dn[:] = [d for d in dn if d not in SKIP_DIRS]
            for f in (x for x in fn if x.endswith(".py")):
                with open(os.path.join(dp, f), encoding="utf-8") as fh:
                    tree = ast.parse(fh.read())
                for fnode in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
                    body = ast.unparse(fnode)
                    if "'--permanent'" in body and re.search(r"(add|remove)-(interface|port|service|source)", body):
                        seen.append(fnode.name)
                        self.assertIn("durable.sync_folder(", body, f"{f}:{fnode.name}")
        self.assertGreaterEqual(len(seen), 4, seen)

    def test_the_agent_ships_the_same_helper(self):
        self.assertTrue(filecmp.cmp(os.path.join(ROOT, "durable.py"), os.path.join(ROOT, "agent", "durable.py"), shallow=False))

    def test_every_program_that_writes_state_turns_it_on(self):
        for f in ("twinax.py", "core.py", "agent/twinax_agent.py", "agent/conrecd.py", "agent/l6g_selfupdate.py",
                  "agent/reserve.py", "accounts.py", "cluster.py", "l6g_firstboot.py", "l6g_update.py", "labswap.py",
                  "registry.py", "stores.py", "movein/copystep.py", "movein/gns3lab.py"):
            with open(os.path.join(ROOT, f), encoding="utf-8") as fh:
                self.assertRegex(fh.read(), r"(?m)^import durable\b|^import [a-z_, ]*\bdurable\b", f)

    def test_a_program_that_imports_it_renames_durably(self):
        out = subprocess.run([sys.executable, "-c", "import os, sys; sys.path.insert(0, sys.argv[1]); import durable; "
                              "print(os.replace is durable.replace, os.rename is durable.replace)", ROOT],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.stdout.split(), ["True", "True"], out.stderr)


class TheHelper(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_the_data_is_on_disk_before_the_rename_and_the_folder_after(self):
        src, dst, order = os.path.join(self.d, "a.part"), os.path.join(self.d, "a"), []
        with open(src, "w") as f:
            f.write("new")
        real_sync, real_rename = os.fsync, durable._rename
        with mock.patch.object(durable.os, "fsync", lambda fd: (order.append(("sync", os.readlink(f"/proc/self/fd/{fd}"))), real_sync(fd))), \
                mock.patch.object(durable, "_rename", lambda *a, **k: (order.append(("rename",)), real_rename(*a, **k))):
            durable.replace(src, dst)
        self.assertEqual(order, [("sync", src), ("rename",), ("sync", self.d)])
        with open(dst) as f:
            self.assertEqual(f.read(), "new")

    def test_a_failed_sync_leaves_the_old_file_whole(self):
        dst = os.path.join(self.d, "s.json")
        durable.write(dst, "old")
        with mock.patch.object(durable.os, "fsync", side_effect=OSError(errno.EIO, "I/O error")):
            with self.assertRaises(OSError):
                durable.write(dst, "new")
        with open(dst) as f:
            self.assertEqual(f.read(), "old")
        self.assertEqual(os.listdir(self.d), ["s.json"], "no temp file left")

    def test_a_disk_error_after_the_rename_is_said_never_raised(self):
        """Re-audit 12-14, E1-N6: the folder's sync failed after the rename had happened; the caller took it for a rename
        that had not, and put nothing back."""
        real = os.fsync

        def fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EIO, "I/O error")
            return real(fd)
        src, dst = os.path.join(self.d, "n.part"), os.path.join(self.d, "n")
        for move in (durable.replace, durable.link, lambda a, b: (durable._rename(a, b), durable.renamed(a, b))):
            with open(src, "w") as f:
                f.write("x")
            with mock.patch.object(durable.os, "fsync", fsync), self.assertLogs("durable", "WARNING") as said:
                move(src, dst)
            self.assertIn("I/O error", said.output[0])
            self.assertTrue(os.path.exists(dst))
            os.unlink(dst)
            if os.path.exists(src):
                os.unlink(src)

    def test_a_folder_set_aside_is_not_read_through(self):
        """E1-N8: a lab's folder (gigabytes of disks) was synced file by file to be moved out of the way."""
        src, dst, order = os.path.join(self.d, "lab"), os.path.join(self.d, "gone", "lab"), []
        os.makedirs(src)
        os.makedirs(os.path.dirname(dst))
        open(os.path.join(src, "disk"), "w").close()
        real = os.fsync
        with mock.patch.object(durable.os, "fsync", lambda fd: (order.append(os.readlink(f"/proc/self/fd/{fd}")), real(fd))[1]):
            durable.moved(src, dst)
        self.assertTrue(os.path.exists(os.path.join(dst, "disk")))
        self.assertEqual(sorted(order), sorted([self.d, os.path.dirname(dst)]))

    def test_a_filesystem_with_nothing_to_sync_is_not_an_error(self):
        src, dst = os.path.join(self.d, "b.part"), os.path.join(self.d, "b")
        open(src, "w").close()
        with mock.patch.object(durable.os, "fsync", side_effect=OSError(errno.EINVAL, "Invalid argument")):
            durable.replace(src, dst)
        self.assertTrue(os.path.exists(dst))

    def test_a_fifo_is_renamed_without_being_opened(self):
        src, dst = os.path.join(self.d, "f.part"), os.path.join(self.d, "f")
        os.mkfifo(src)
        durable.replace(src, dst)                                 # opening a FIFO with no writer would block here
        self.assertTrue(stat.S_ISFIFO(os.lstat(dst).st_mode))

    def test_a_folder_is_renamed_too(self):
        src, dst = os.path.join(self.d, "tree.new"), os.path.join(self.d, "tree")
        os.makedirs(os.path.join(src, "usr", "bin"))
        for n in ("a", os.path.join("usr", "bin", "sh")):
            with open(os.path.join(src, n), "w") as f:
                f.write("x")
        os.symlink("/etc/passwd", os.path.join(src, "ln"))                   # a link: never followed, never opened
        order, real_sync, real_rename = [], os.fsync, durable._rename
        with mock.patch.object(durable.os, "fsync", lambda fd: (order.append(os.readlink(f"/proc/self/fd/{fd}")), real_sync(fd))[1]), \
                mock.patch.object(durable, "_rename", lambda *a, **k: (order.append("rename"), real_rename(*a, **k))[1]):
            durable.replace(src, dst)
        self.assertTrue(os.path.isdir(dst))
        before = order[:order.index("rename")]
        # the files and folders inside it are on the disk before it gets its name (review ar19, item 1: a container's
        # mark written after the rename outlived empty files)
        self.assertEqual(sorted(before), sorted([os.path.join(src, "a"), os.path.join(src, "usr", "bin", "sh"), src,
                                                 os.path.join(src, "usr"), os.path.join(src, "usr", "bin")]))
        self.assertEqual(order[order.index("rename") + 1:], [self.d])

    def test_a_folder_rewritten_by_another_program_is_synced_file_by_file(self):
        for n in ("trusted.xml", "public.xml"):
            open(os.path.join(self.d, n), "w").close()
        os.mkfifo(os.path.join(self.d, "fifo"))
        synced, real = [], os.fsync
        with mock.patch.object(durable.os, "fsync", lambda fd: (synced.append(os.readlink(f"/proc/self/fd/{fd}")), real(fd))):
            durable.sync_folder(self.d)
            durable.sync_folder(os.path.join(self.d, "none"))          # no such folder: nothing, no error
        self.assertEqual(sorted(synced), sorted([os.path.join(self.d, "public.xml"), os.path.join(self.d, "trusted.xml"), self.d]))

    def test_a_hard_link_is_durable_too(self):
        src, dst = os.path.join(self.d, "l.tmp"), os.path.join(self.d, "lab.unl")
        with open(src, "w") as f:
            f.write("x")
        synced, real = [], os.fsync
        with mock.patch.object(durable.os, "fsync", lambda fd: (synced.append(os.readlink(f"/proc/self/fd/{fd}")), real(fd))):
            os.link(src, dst)                                          # installed: os.link is durable.link
        self.assertEqual(synced, [src, self.d])
        with self.assertRaises(FileExistsError):
            os.link(src, dst)                                          # the name taken: refused as before

    def test_write_keeps_the_old_mode_or_takes_the_one_given(self):
        p = os.path.join(self.d, "k")
        durable.write(p, b"\x00\x01", mode=0o600)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        durable.write(p, "again")
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        with open(p) as f:
            self.assertEqual(f.read(), "again")

    def test_a_temp_file_a_cut_left_is_never_listed_as_a_config_set(self):
        """Review ar19, item 3: a whole `<set>.json.part<pid>-<tid>` showed as a second set that delete never reached."""
        with mock.patch("os.makedirs"):
            import core
        core._dump({"name": "a", "created": 1, "nodes": {}}, os.path.join(self.d, "a.json"))
        shutil.copy(os.path.join(self.d, "a.json"), os.path.join(self.d, "a.json.part12-34"))
        with mock.patch.object(core, "set_dir", lambda lab, ck: self.d), mock.patch.object(core, "need_lab", lambda u: "/x.yaml"):
            self.assertEqual([s["name"] for s in core.configs_list({}, "")], ["a"])

    def test_two_threads_saving_one_file_leave_one_whole_version_and_no_temp_file(self):
        import threading
        p, bad = os.path.join(self.d, "t"), []

        def save(c):
            for _ in range(100):
                durable.write(p, c * 5000)
                with open(p) as f:
                    t = f.read()
                if t not in ("a" * 5000, "b" * 5000):
                    bad.append(len(t))
        ts = [threading.Thread(target=save, args=(c,)) for c in "ab"]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(bad, [])
        self.assertEqual(os.listdir(self.d), ["t"])

    def test_a_second_copy_of_the_module_does_not_wrap_itself(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("durable_copy", os.path.join(ROOT, "agent", "durable.py"))
        copy = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(copy)
            self.assertIs(copy._rename, durable._rename)
            src, dst = os.path.join(self.d, "c.part"), os.path.join(self.d, "c")
            open(src, "w").close()
            os.replace(src, dst)                                  # would recurse forever if the copy wrapped durable.replace
            self.assertTrue(os.path.exists(dst))
        finally:
            durable.install()


if __name__ == "__main__":
    unittest.main()

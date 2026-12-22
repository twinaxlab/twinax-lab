"""imagepaths (lane L8, contract C5): twinax's image folder with EVE's read after it, and overlays rebased, never copied."""
import os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import imagepaths  # noqa: E402

QEMU_IMG = shutil.which("qemu-img")


def touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class Folders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.new = os.path.join(self.tmp.name, "twinax")
        self.old = os.path.join(self.tmp.name, "addons")

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_image_is_one_folders_never_the_disks_of_two(self):
        """Audit 12-08, M72: an image uploaded under the name of one in the old folder got the old one's extra disks
        mixed in (file by file), and a device started with disks of two versions."""
        touch(f"{self.old}/qemu/vios-15.6/virtioa.qcow2", b"old")
        touch(f"{self.old}/qemu/vios-15.6/virtiob.qcow2", b"bb")
        self.assertEqual(imagepaths.files_of("qemu", "vios-15.6", root=self.new, legacy=self.old),
                         [("virtioa.qcow2", 3), ("virtiob.qcow2", 2)])                  # only in the old folder: read there
        touch(f"{self.new}/qemu/vios-15.6/virtioa.qcow2", b"new!")                     # uploaded here under the same name
        self.assertEqual(imagepaths.files_of("qemu", "vios-15.6", root=self.new, legacy=self.old), [("virtioa.qcow2", 4)])
        self.assertEqual(imagepaths.path_of("qemu", "vios-15.6", "virtioa.qcow2", root=self.new, legacy=self.old),
                         f"{self.new}/qemu/vios-15.6/virtioa.qcow2")
        with self.assertRaises(FileNotFoundError):                                     # the old image's second disk is not this one's
            imagepaths.path_of("qemu", "vios-15.6", "virtiob.qcow2", root=self.new, legacy=self.old)
        touch(f"{self.new}/qemu/vios-15.6/README.txt")                                # Codex part 3, D14: a notes file alone
        os.remove(f"{self.new}/qemu/vios-15.6/virtioa.qcow2")                         # is not an image: the old one stays read
        self.assertEqual(imagepaths.files_of("qemu", "vios-15.6", root=self.new, legacy=self.old),
                         [("virtioa.qcow2", 3), ("virtiob.qcow2", 2)])
        touch(f"{self.new}/iol/bin/new.bin")                                           # images side by side: file by file
        touch(f"{self.old}/iol/bin/old.bin")
        self.assertEqual([n for n, _ in imagepaths.files_of("iol", "bin", root=self.new, legacy=self.old)], ["new.bin", "old.bin"])

    def test_eve_folder_gone_means_only_twinax(self):
        touch(f"{self.new}/iol/bin/router.bin")
        self.assertEqual(imagepaths.roots(self.new, legacy=self.old), [self.new])
        self.assertEqual(imagepaths.files_of("iol", "bin", root=self.new, legacy=self.old), [("router.bin", 1)])
        self.assertEqual(imagepaths.files_of("iol", "lib", root=self.new, legacy=self.old), [])

    def test_names_that_leave_the_folder_are_refused(self):
        touch(f"{self.tmp.name}/secret.txt")
        touch(f"{self.new}/qemu/a/hda.qcow2")
        for kind, image, name in (("qemu", "a", "../../secret.txt"), ("qemu", "..", "secret.txt"), ("..", "x", "y"),
                                  ("qemu", "a", ".hidden"), ("qemu", "a/b", "hda.qcow2")):
            with self.assertRaises(ValueError):
                imagepaths.path_of(kind, image, name, root=self.new, legacy=self.old)
        self.assertEqual(imagepaths.files_of("qemu", "../..", root=self.new, legacy=self.old), [])
        with self.assertRaises(FileNotFoundError):
            imagepaths.path_of("qemu", "a", "hdb.qcow2", root=self.new, legacy=self.old)
        with self.assertRaises(ValueError):
            imagepaths.dir_of("qemu", "../x", root=self.new)

    def test_writes_go_to_twinax_only(self):
        os.makedirs(f"{self.old}/qemu")
        self.assertEqual(imagepaths.dir_of("qemu", "linux-9", root=self.new), f"{self.new}/qemu/linux-9")

    def test_a_folder_not_a_file_and_a_link_is_not_listed_as_a_file(self):
        os.makedirs(f"{self.new}/qemu/x/sub")
        touch(f"{self.new}/qemu/x/hda.qcow2")
        os.symlink("/etc/hostname", f"{self.new}/qemu/x/link.qcow2")
        names = [n for n, _ in imagepaths.files_of("qemu", "x", root=self.new, legacy=self.old)]
        self.assertIn("hda.qcow2", names)
        self.assertNotIn("sub", names)


    def test_the_licence_file_is_never_lost_to_an_empty_new_one(self):
        self.assertEqual(imagepaths.licence_path(self.new, self.old), f"{self.new}/iol/bin/iourc")   # neither: written in twinax's
        touch(f"{self.old}/iol/bin/iourc", b"[license]\nhp = 0123456789abcdef;\n")
        self.assertEqual(imagepaths.licence_path(self.new, self.old), f"{self.old}/iol/bin/iourc")   # EVE's only: that one
        touch(f"{self.new}/iol/bin/iourc", b"[license]\n")
        self.assertEqual(imagepaths.licence_path(self.new, self.old), f"{self.new}/iol/bin/iourc")   # moved: twinax's

    def test_dynamips_images_lie_side_by_side(self):
        """EVE's layout and twinax's: <root>/dynamips/<file>, asked for as image "" (clusterspec) or "bin" (cluster)."""
        touch(f"{self.new}/dynamips/c7200-adv.image", b"new!")
        touch(f"{self.old}/dynamips/c3725-adv.image", b"old")
        touch(f"{self.old}/dynamips/c7200-adv.image", b"stale")
        for image in ("", "bin"):
            with self.subTest(image=image):
                self.assertEqual(imagepaths.files_of("dynamips", image, root=self.new, legacy=self.old),
                                 [("c3725-adv.image", 3), ("c7200-adv.image", 4)])
                self.assertEqual(imagepaths.path_of("dynamips", image, "c3725-adv.image", root=self.new, legacy=self.old),
                                 f"{self.old}/dynamips/c3725-adv.image")
                self.assertEqual(imagepaths.path_of("dynamips", image, "c7200-adv.image", root=self.new, legacy=self.old),
                                 f"{self.new}/dynamips/c7200-adv.image")
                self.assertEqual(imagepaths.dir_of("dynamips", image, root=self.new), f"{self.new}/dynamips")
                with self.assertRaises(ValueError):
                    imagepaths.path_of("dynamips", image, "../iol/bin/x", root=self.new, legacy=self.old)
        for kind, image in (("dynamips", "other"), ("dynamips", ".."), ("qemu", ""), ("iol", "")):
            with self.subTest(kind=kind, image=image):
                self.assertEqual(imagepaths.files_of(kind, image, root=self.new, legacy=self.old), [])
                with self.assertRaises(ValueError):
                    imagepaths.path_of(kind, image, "c7200-adv.image", root=self.new, legacy=self.old)

    def test_a_dynamips_router_is_built_from_the_flat_folder(self):
        """Through clusterspec.build as the master runs it (L6a2's Dynamips builder; skipped while that patch is not in)."""
        try:
            from test_dynamips_wiring import LAB, ADDR, IMAGE, TPL, router
            import clusterspec
        except ImportError:
            self.skipTest("lane L6a2's Dynamips builder (eve-removal-L6a2.patch) is not applied to this tree")
        touch(f"{self.old}/dynamips/{IMAGE}", b"12345")
        files = lambda kind, image: imagepaths.files_of(kind, image, root=self.new, legacy=self.old)
        s = clusterspec.build(LAB, {"networks": {}, "nodes": {3: router(3, "R3")}}, 3, 1, TPL["c3725"], 32899, {"3": "sat1"}, ADDR, files)
        self.assertEqual(s["dyn"]["files"], [{"file": IMAGE, "size": 5}])


@unittest.skipUnless(QEMU_IMG, "qemu-img is not installed")
class Rebase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.old, self.new, self.run_dir = f"{t}/addons", f"{t}/images", f"{t}/tmp"
        os.makedirs(f"{self.old}/qemu/vios-15.6")
        os.makedirs(f"{self.old}/qemu/raw-1")
        self.base = f"{self.old}/qemu/vios-15.6/virtioa.qcow2"
        self.img(["create", "-f", "qcow2", self.base, "16M"])
        self.img(["create", "-f", "raw", f"{self.old}/qemu/raw-1/hda.img", "1M"])
        self.ov1 = f"{self.run_dir}/0/lab/1/virtioa.qcow2"
        self.ov2 = f"{self.run_dir}/0/lab/2/hda.qcow2"
        os.makedirs(os.path.dirname(self.ov1))
        os.makedirs(os.path.dirname(self.ov2))
        self.img(["create", "-f", "qcow2", "-b", self.base, "-F", "qcow2", self.ov1])
        self.img(["create", "-f", "qcow2", "-b", f"{self.old}/qemu/raw-1/hda.img", "-F", "raw", self.ov2])
        self.img(["snapshot", "-c", "before", self.ov1])             # a snapshot inside the overlay must stay
        own = f"{self.run_dir}/0/lab/1/child.qcow2"                  # an overlay on the device's own disk: relative, not ours
        subprocess.run([QEMU_IMG, "create", "-f", "qcow2", "-b", "virtioa.qcow2", "-F", "qcow2", own], cwd=os.path.dirname(own),
                       check=True, capture_output=True)

    def tearDown(self):
        self.tmp.cleanup()

    def img(self, args):
        subprocess.run([QEMU_IMG, *args], check=True, capture_output=True)

    def backing(self, path):
        return imagepaths.qcow2.info(path)["backing"]

    def move_bases(self):
        shutil.copytree(self.old, self.new)

    def test_dry_run_says_what_would_change_and_changes_nothing(self):
        self.move_bases()
        with open(self.ov1, "rb") as f:
            before = f.read()
        rows = imagepaths.rebase_overlays(self.old, self.new, where=[self.run_dir])
        self.assertEqual(sorted((r["overlay"], r["state"], r["format"]) for r in rows),
                         [(self.ov1, "would", "qcow2"), (self.ov2, "would", "raw")])
        with open(self.ov1, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_real_run_rewrites_headers_keeps_data_and_snapshots(self):
        self.move_bases()
        size = os.path.getsize(self.ov1)
        rows = imagepaths.rebase_overlays(self.old, self.new, where=[self.run_dir], dry_run=False)
        self.assertEqual({r["state"] for r in rows}, {"done"})
        self.assertEqual(self.backing(self.ov1), f"{self.new}/qemu/vios-15.6/virtioa.qcow2")
        self.assertEqual(self.backing(self.ov2), f"{self.new}/qemu/raw-1/hda.img")
        self.assertEqual(os.path.getsize(self.ov1), size)                 # a header rewrite, never a copy of the data
        snaps = subprocess.run([QEMU_IMG, "snapshot", "-l", self.ov1], capture_output=True, text=True).stdout
        self.assertIn("before", snaps)
        shutil.rmtree(self.old)                                           # the old folder gone: the chain still opens
        chk = subprocess.run([QEMU_IMG, "info", "--backing-chain", self.ov1], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)
        self.assertEqual(imagepaths.rebase_overlays(self.old, self.new, where=[self.run_dir]), [])   # a second run: nothing left

    def test_a_missing_new_base_refuses_the_whole_run(self):
        os.makedirs(f"{self.new}/qemu/vios-15.6")
        shutil.copy(self.base, f"{self.new}/qemu/vios-15.6/")            # raw-1 not moved yet
        rows = imagepaths.rebase_overlays(self.old, self.new, where=[self.run_dir], dry_run=False)
        self.assertEqual({r["overlay"]: r["state"] for r in rows}, {self.ov1: "refused", self.ov2: "missing"})
        self.assertEqual(self.backing(self.ov1), self.base)              # nothing half done

    def test_a_refused_rebase_is_reported_and_left_as_it_was(self):
        self.move_bases()
        rows = imagepaths.rebase_overlays(self.old, self.new, where=[self.run_dir], dry_run=False,
                                          run=lambda cmd: (1, "qemu-img: Failed to get \"write\" lock\nIs another process using the image?"))
        self.assertEqual({r["state"] for r in rows}, {"failed"})
        self.assertIn("another process", rows[0]["why"])
        self.assertEqual(self.backing(self.ov1), self.base)

    def test_an_overlay_a_process_holds_open_is_never_rebased(self):
        """A device on a QEMU without image locking (EVE's older ones) holds its overlay open, and qemu-img would rewrite
        it under the running device: refused by who holds it (/proc/<pid>/fd), in the dry run and the real one."""
        self.move_bases()
        with open(self.ov1, "rb"):                                       # this test is the running device
            dry = {r["overlay"]: r for r in imagepaths.rebase_overlays(self.old, self.new, where=[self.run_dir])}
            rows = {r["overlay"]: r for r in imagepaths.rebase_overlays(self.old, self.new, where=[self.run_dir], dry_run=False)}
        self.assertEqual((dry[self.ov1]["state"], dry[self.ov2]["state"]), ("busy", "would"))
        self.assertEqual((rows[self.ov1]["state"], rows[self.ov2]["state"]), ("busy", "done"))
        self.assertIn(str(os.getpid()), rows[self.ov1]["why"])
        self.assertEqual(self.backing(self.ov1), self.base)               # left exactly as it was
        self.assertEqual(self.backing(self.ov2), f"{self.new}/qemu/raw-1/hda.img")
        self.assertEqual({r["state"] for r in imagepaths.rebase_overlays(self.old, self.new, where=[self.run_dir], dry_run=False)},
                         {"done"})                                        # the device stopped: the next run takes it

    def test_the_old_folder_itself_is_never_rewritten(self):
        chained = f"{self.old}/qemu/vios-15.6/child.qcow2"                 # an image that is an overlay of another, in EVE's folder
        self.img(["create", "-f", "qcow2", "-b", self.base, "-F", "qcow2", chained])
        self.move_bases()
        rows = imagepaths.rebase_overlays(self.old, self.new, where=[self.old, self.new], dry_run=False)
        self.assertEqual([r["overlay"] for r in rows], [f"{self.new}/qemu/vios-15.6/child.qcow2"])
        self.assertEqual(self.backing(chained), self.base)
        self.assertEqual(self.backing(f"{self.new}/qemu/vios-15.6/child.qcow2"), f"{self.new}/qemu/vios-15.6/virtioa.qcow2")


if __name__ == "__main__":
    unittest.main()

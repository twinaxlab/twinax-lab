import io, os, subprocess, sys, tarfile, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
import twinaxqemu


def tarball(path, members):
    with tarfile.open(path, "w:xz") as t:
        for name, data in members:
            i = tarfile.TarInfo(name)
            i.size, i.mode = len(data), 0o755
            t.addfile(i, io.BytesIO(data))


FAKE = b"#!/bin/sh\necho 'QEMU emulator version 9.9.9'\n"


class TwinaxQemu(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        p = patch.object(twinaxqemu, "ROOT", os.path.join(self.d, "root"))     # given back after each test: a later module never
        p.start()                                                            # finds this test's installed QEMU as "current"
        self.addCleanup(p.stop)

    def test_bin_falls_back_to_the_distro_binary(self):
        self.assertEqual(twinaxqemu.bin("qemu-img"), "qemu-img")
        self.assertIsNone(twinaxqemu.current())

    def test_install_makes_it_current_and_bin_uses_it(self):
        t = os.path.join(self.d, "q.tar.xz")
        tarball(t, [("9.9.9/bin/qemu-system-x86_64", FAKE), ("9.9.9/bin/qemu-img", FAKE)])
        twinaxqemu.install("9.9.9", t)
        self.assertEqual(twinaxqemu.current(), "9.9.9")
        self.assertTrue(twinaxqemu.bin("qemu-img").endswith("/current/bin/qemu-img"))

    def test_a_tar_that_escapes_or_does_not_run_changes_nothing(self):
        t = os.path.join(self.d, "bad.tar.xz")
        tarball(t, [("../evil", b"x")])
        with self.assertRaises(ValueError):
            twinaxqemu.install("9.9.9", t)
        tarball(t, [("9.9.9/bin/qemu-system-x86_64", b"#!/bin/sh\nexit 3\n")])
        with self.assertRaises(RuntimeError):
            twinaxqemu.install("9.9.9", t)
        self.assertIsNone(twinaxqemu.current())
        with self.assertRaises(ValueError):
            twinaxqemu.install("../../x", t)


if __name__ == "__main__":
    unittest.main()

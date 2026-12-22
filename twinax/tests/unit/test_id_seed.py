"""A7: device ids (machine uuid, cloud-init instance) come from the server's own seed word, so a server converted from an
earlier layout keeps every device's identity (no guest sees a new machine or runs its first boot again)."""
import os, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import twinaxnames  # noqa: E402


class Seed(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.f = os.path.join(self.d, "id-seed")
        p = mock.patch.object(twinaxnames, "ID_SEED_FILE", self.f)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(twinaxnames._seed.clear)
        twinaxnames._seed.clear()

    def test_the_file_says_the_word_else_twinax(self):
        self.assertEqual(twinaxnames.id_seed(), "twinax")                      # a fresh server before install wrote it
        twinaxnames._seed.clear()
        with open(self.f, "w") as f:
            f.write("old\n")
        self.assertEqual(twinaxnames.id_seed(self.f), "old")
        for text in ("", "Bad Word", "x" * 17):                                # cut by a power loss, or not ours: never a guess
            with open(self.f, "w") as f:
                f.write(text)
            with self.assertRaises(ValueError):
                twinaxnames.id_seed(self.f)
            with self.assertRaises(ValueError):
                twinaxnames.id_seed()
            self.assertEqual(twinaxnames._seed, [], text)

    def test_read_once_and_a_file_that_cannot_be_read_is_never_a_guess(self):
        with open(self.f, "w") as f:
            f.write("old\n")
        self.assertEqual(twinaxnames.id_seed(), "old")
        os.remove(self.f)
        self.assertEqual(twinaxnames.id_seed(), "old")                         # cached: ids never change under a running server
        twinaxnames._seed.clear()
        os.mkdir(self.f)                                                       # there, but not readable as a file
        with self.assertRaises(OSError):
            twinaxnames.id_seed()
        self.assertEqual(twinaxnames._seed, [])

    def test_the_cloud_init_instance_and_the_machine_uuid_follow_it(self):
        import uuid
        import day0files
        with mock.patch("os.makedirs"):                                        # never the server's folders
            import clusterspec
        lab = "17b29a17-0000-4000-8000-000000000000"
        with open(self.f, "w") as f:
            f.write("old\n")
        self.assertEqual(day0files.context(lab, 3, "R3")["instance"], "old-17b29a17-3")
        self.assertEqual(clusterspec.node_uuid(lab, 3, {}), str(uuid.uuid5(uuid.NAMESPACE_URL, f"old:{lab}:3")))   # its MAC
        self.assertEqual(clusterspec.node_uuid(lab, 3, {"uuid": "6f1c3c2e-0000-4000-8000-000000000003"}),
                         "6f1c3c2e-0000-4000-8000-000000000003")               # a node that names its own keeps it

if __name__ == "__main__":
    unittest.main()

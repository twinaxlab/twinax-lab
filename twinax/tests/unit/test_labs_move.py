"""Part 8 step 3: the labs move once from EVE's /opt/unetlab/labs to twinax's own folder (labswap.move_tree, run by
install.sh before the new code). Every step is a rename, a cut run is finished by the next, nothing is ever deleted, and a
run that cannot move says why with nothing changed."""
import os, shutil, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import labswap  # noqa: E402


class MoveTree(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.old = os.path.join(self.root, "opt", "unetlab", "labs")
        self.new = os.path.join(self.root, "var", "lib", "twinax", "labs")
        os.makedirs(os.path.join(self.old, "f"))
        self.write(self.old + "/a.unl", "A")
        self.write(self.old + "/f/b.unl", "B")
        self.said = []

    def write(self, p, text):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def read(self, p):
        with open(p) as f:
            return f.read()

    def move(self):
        return labswap.move_tree(self.old, self.new, say=self.said.append, now=0)

    def assert_moved(self):
        self.assertEqual((self.read(self.new + "/a.unl"), self.read(self.new + "/f/b.unl")), ("A", "B"))
        self.assertTrue(os.path.islink(self.old))
        self.assertEqual(self.read(self.old + "/a.unl"), "A")                     # old paths still reach the labs

    def test_same_disk_is_one_rename_with_the_restores_set_aside_tree_and_a_link_left(self):
        self.write(labswap.old_of(self.old) + "/x/c.unl", "C")
        self.assertIsNone(self.move())
        self.assert_moved()
        self.assertEqual(self.read(labswap.old_of(self.new) + "/x/c.unl"), "C")
        self.assertFalse(os.path.lexists(self.old + ".restore-old"))
        self.assertIsNone(self.move())                                             # again: nothing to do
        self.assert_moved()

    def test_another_disk_copies_keeps_the_original_aside_and_never_deletes_it(self):
        real = os.stat
        other = lambda p, *a, **k: os.stat_result((*real(p)[:2], 999, *real(p)[3:])) \
            if os.path.realpath(p).startswith(os.path.join(self.root, "var")) else real(p, *a, **k)
        with patch.object(labswap.os, "stat", other):
            self.assertIsNone(self.move())
        self.assert_moved()
        aside =[d for d in os.listdir(os.path.dirname(self.old)) if d.startswith("labs.moved-")]
        self.assertEqual(len(aside), 1, aside)
        self.assertEqual(self.read(os.path.join(os.path.dirname(self.old), aside[0], "a.unl")), "A")
        self.assertTrue(any("copied to" in s for s in self.said), self.said)

    def test_one_disk_under_two_mounts_is_copied_when_the_rename_is_refused(self):
        """Part 8 step 4 self-review: same st_dev, but a bind mount between them: rename says EXDEV (it crashed)."""
        import errno
        real = os.rename

        def rename(a, b):
            if a == self.old and b == self.new:
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real(a, b)
        with patch.object(labswap.os, "rename", rename):
            self.assertIsNone(self.move())
        self.assert_moved()
        self.assertTrue(any("copied to" in s for s in self.said), self.said)

    def test_a_copy_cut_before_its_end_is_made_again(self):
        os.makedirs(self.new + ".part")
        self.write(self.new + ".part/half.unl", "?")
        real = os.stat
        other = lambda p, *a, **k: os.stat_result((*real(p)[:2], 999, *real(p)[3:])) \
            if os.path.realpath(p).startswith(os.path.join(self.root, "var")) else real(p, *a, **k)
        with patch.object(labswap.os, "stat", other):
            self.assertIsNone(self.move())
        self.assert_moved()
        self.assertFalse(os.path.exists(self.new + "/half.unl"))

    def test_a_copy_cut_after_the_original_was_set_aside_is_finished(self):
        shutil.copytree(self.old, self.new + ".part")
        os.rename(self.old, self.old + ".moved-1")
        self.assertIsNone(self.move())
        self.assert_moved()

    def test_a_run_cut_before_its_link_gets_the_link_next_time(self):
        os.makedirs(os.path.dirname(self.new))
        os.rename(self.old, self.new)
        self.assertIsNone(self.move())
        self.assert_moved()

    def test_an_empty_new_folder_takes_the_labs(self):
        os.makedirs(self.new)
        self.assertIsNone(self.move())
        self.assert_moved()

    def test_labs_in_both_places_move_nothing(self):
        self.write(self.new + "/other.unl", "O")
        self.write(labswap.old_of(self.old) + "/x.unl", "X")
        why = self.move()
        self.assertIn("both", why)
        self.assertTrue(os.path.isdir(self.old) and not os.path.islink(self.old))
        self.assertEqual(self.read(self.old + "/a.unl"), "A")
        self.assertEqual(sorted(os.listdir(self.new)), ["other.unl"])
        self.assertTrue(os.path.isdir(labswap.old_of(self.old)))

    def test_a_restore_still_marked_moves_nothing(self):
        self.write(labswap.mark_of(self.old), "/nowhere-staged\n")
        os.makedirs(labswap.old_of(self.old))
        self.write(labswap.old_of(self.old) + "/z.unl", "Z")
        with patch.object(labswap, "put_back", lambda *a, **k: False):              # as if it could not be put back
            why = self.move()
        self.assertIn("still being finished", why)
        self.assertTrue(os.path.isdir(self.old) and not os.path.islink(self.old))
        self.assertFalse(os.path.exists(self.new))

    def test_a_cut_restore_is_put_back_first_then_moved(self):
        os.rename(self.old, labswap.old_of(self.old))                               # the live tree set aside, then cut
        self.write(labswap.mark_of(self.old), "\n")
        self.assertIsNone(self.move())
        self.assert_moved()
        self.assertFalse(os.path.lexists(labswap.mark_of(self.old)))

    def test_nothing_there_does_nothing(self):
        shutil.rmtree(os.path.join(self.root, "opt"))
        self.assertIsNone(self.move())
        self.assertFalse(os.path.lexists(self.new))
        self.assertFalse(os.path.lexists(self.old))
        self.assertFalse(os.path.lexists(os.path.dirname(self.new)))                # not even its parent (a sandbox can't)

    def test_a_move_cut_between_its_two_renames_is_finished_never_undone(self):
        """Review of step 3, item 3: labs moved, the restore's set-aside tree not yet: a rerun took that older tree for
        a cut restore, put it back as the live labs and refused (the old release then served the older labs)."""
        os.makedirs(labswap.old_of(self.old))
        self.write(labswap.old_of(self.old) + "/z.unl", "Z")
        os.makedirs(os.path.dirname(self.new))
        os.rename(self.old, self.new)                                               # the first rename, then cut
        self.assertIsNone(self.move())
        self.assert_moved()
        self.assertEqual(self.read(labswap.old_of(self.new) + "/z.unl"), "Z")
        self.assertFalse(os.path.lexists(self.old + ".restore-old"))

    def test_a_restore_cut_in_its_data_phase_moves_nothing(self):
        """Review of step 3, item 4: the swap's mark goes before the data phase; only its journal says the restore is not
        finished. A move then left the journal behind the old path and the next start never finished that restore."""
        self.write(labswap.journal_of(self.old), "{}")
        why = self.move()
        self.assertIn("still being finished", why)
        self.assertTrue(os.path.isdir(self.old) and not os.path.islink(self.old))
        self.assertFalse(os.path.exists(self.new))


if __name__ == "__main__":
    unittest.main()

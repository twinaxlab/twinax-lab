import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
import conrec

LAB = "9858adcd-0000-4000-8000-000000000001"


def rec(**kw):
    return conrec.Record(tempfile.mkdtemp(), LAB, 3, **kw)


class Boots(unittest.TestCase):
    def test_bytes_from_the_first_one_split_by_boot(self):
        r = rec()
        self.assertIsNone(r.current())
        self.assertEqual(r.new_boot(), 1)
        r.write(b"Booting\r\n"); r.write(b"Switch>")
        self.assertEqual(r.new_boot(), 2)
        r.write(b"second boot\r\n")
        self.assertEqual(r.read(1)["data"], b"Booting\r\nSwitch>")
        self.assertEqual(r.read()["data"], b"second boot\r\n")              # the current boot only: never mixed with an earlier one
        self.assertEqual(r.first_line(1), "Booting")
        self.assertEqual([(b["n"], b["bytes"], b["ended"] is None) for b in r.boots()], [(1, 16, False), (2, 13, True)])

    def test_read_by_offset_and_unknown_boot(self):
        r = rec(); r.new_boot(); r.write(b"0123456789")
        got = r.read(None, 4, 3)
        self.assertEqual((got["data"], got["offset"], got["next"], got["boots"]), (b"456", 4, 7, [1]))
        self.assertEqual(r.read(9)["data"], b"")
        self.assertEqual(r.read(None, 99)["data"], b"")

    def test_write_without_a_boot_is_an_error_not_a_silent_loss(self):
        with self.assertRaises(RuntimeError):
            rec().write(b"x")

    def test_survives_a_recorder_restart_in_the_same_boot(self):
        root = tempfile.mkdtemp()
        a = conrec.Record(root, LAB, 3); a.new_boot(); a.write(b"before ")
        b = conrec.Record(root, LAB, 3)                                    # a new process: nothing in memory
        self.assertEqual(b.resume(), 1)
        b.write(b"after")
        self.assertEqual(b.read()["data"], b"before after")
        self.assertEqual(b.tail(), b"before after")
        self.assertEqual(len(b.boots()), 1)

    def test_resume_on_a_device_that_never_started_opens_its_first_boot(self):
        r = rec()
        self.assertEqual(r.resume(), 1)
        r.write(b"x")
        self.assertEqual(r.read()["data"], b"x")

    def test_a_moved_devices_earlier_text_goes_in_front_of_the_same_boot(self):
        r = rec(); r.resume()                                               # the target of a live move: its first boot here
        r.write(b"after the move\r\n")
        early = b"GRUB\r\nbooted on the other machine\r\n"
        self.assertEqual(r.prepend(early), len(early) + len(b"after the move\r\n"))
        self.assertEqual(r.read()["data"], b"GRUB\r\nbooted on the other machine\r\nafter the move\r\n")
        self.assertEqual((r.first_line(), len(r.boots())), ("GRUB", 1))
        r.write(b"still writing")                                           # and it goes on appending
        self.assertTrue(r.read()["data"].endswith(b"after the move\r\nstill writing"))
        self.assertTrue(r.tail().startswith(b"GRUB"))
        with self.assertRaises(RuntimeError):
            rec().prepend(b"x")

    def test_remove(self):
        r = rec(); r.new_boot(); r.write(b"x"); r.remove()
        self.assertFalse(os.path.exists(r.dir))
        self.assertEqual(r.boots(), [])

    def test_bad_lab_name(self):
        with self.assertRaises(ValueError):
            conrec.Record(tempfile.mkdtemp(), "../x", 1)


class Bounds(unittest.TestCase):
    def test_a_boot_keeps_its_head_and_its_newest_bytes(self):
        r = rec(boot_max=1000, head_keep=200)
        r.new_boot()
        r.write(b"H" * 200)
        for i in range(30):
            r.write(bytes([65 + i % 26]) * 100)
        data = r.read()["data"]
        self.assertLessEqual(len(data), 1000 + len(conrec.GAP))
        self.assertTrue(data.startswith(b"H" * 200))
        self.assertEqual(data.count(conrec.GAP), 1)
        self.assertTrue(data.endswith(bytes([65 + 29 % 26]) * 100))
        b = r.boots()[0]
        self.assertEqual(b["bytes"], 3200)                                  # what the device printed, dropped bytes included
        self.assertGreater(b["dropped"], 0)

    def test_oldest_boots_go_first_and_the_current_one_stays(self):
        r = rec(boot_max=1000, device_max=3000, head_keep=100)
        for i in range(6):
            r.new_boot(); r.write(bytes([48 + i]) * 900)
        ns = [b["n"] for b in r.boots()]
        self.assertEqual(ns[-1], 6)
        self.assertNotIn(1, ns)
        self.assertLessEqual(sum(os.path.getsize(os.path.join(r.dir, f)) for f in os.listdir(r.dir) if f.startswith("boot-")), 3000)
        self.assertEqual(r.read()["data"], b"5" * 900)
        self.assertFalse(os.path.exists(os.path.join(r.dir, "boot-1.log")))

    def test_ring_is_bounded(self):
        r = rec(); r.new_boot()
        r.write(b"a" * (conrec.RING + 5000))
        self.assertEqual(len(r.tail()), conrec.RING)


class Unwritable(unittest.TestCase):
    def test_a_write_that_fails_is_counted_said_in_the_file_and_recording_goes_on(self):
        """Review H3 (the Python twin): a file that cannot be written never stops the console; the record says how many
        bytes are missing where they are missing, and goes on by itself once writing works again."""
        r = conrec.Record(tempfile.mkdtemp(), "lab", 1)
        r.new_boot()
        r.write(b"before ")
        os.close(r.f.fileno())                     # the file fails under it, as a full disk would
        r.write(b"lost bytes")                     # no exception: the console goes on
        r.write(b" after")
        self.assertEqual(r.read()["data"], b"before " + conrec.lost_mark(10) + b" after")
        self.assertEqual(r.boots()[-1]["lost"], 10)


    def test_a_size_trim_that_fails_never_raises_out_of_a_write(self):
        """Found reading the fix: the trim shuts the file itself, and its failure shut it a second time (an error of its own
        that would have ended the device's read loop on exactly the full disk the fix is for)."""
        r = conrec.Record(tempfile.mkdtemp(), "lab", 1, boot_max=4096)
        r.new_boot()
        r.write(b"x" * 3000)
        real = os.replace
        def full(*a):
            raise OSError(28, "No space left on device")
        os.replace = full
        try:
            r.write(b"y" * 3000)                   # crosses the bound: the trim cannot put its new file in place
            r.write(b"z" * 10)
        finally:
            os.replace = real
        r.write(b"w" * 10)                         # and recording goes on when the disk has room again
        self.assertTrue(r.read(offset=0, limit=1 << 20)["data"].endswith(b"w" * 10))


if __name__ == "__main__":
    unittest.main()

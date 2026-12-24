"""consoleports.py (A2, G step 3): one console port per device, handed out by the master and kept, so one user's two labs
with the same device numbers run together and a lab takes 255 devices. Before: 32768 + 128 x user + node, the same port
for node 1 of both labs (refused as "held by"), and no port at all for node 128 and up."""
import json, os, sys, tempfile, threading, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import consoleports as cp
import twinaxnames

A, B, C = "aaaaaaaa-0000-0000-0000-000000000001", "bbbbbbbb-0000-0000-0000-000000000002", "cccccccc-0000-0000-0000-000000000003"
NAT = twinaxnames.console_port


class Ports(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = patch.object(cp, "PATH", os.path.join(d.name, "console-ports.json"))
        p.start()
        self.addCleanup(p.stop)
        cp._table = None                                                 # a fresh process: the file read at the first use

    def take(self, lab, node, tenant=1, top=15, busy=(), gone=lambda lab, node: False):
        return cp.take(lab, node, tenant, top, busy, gone)

    def test_a_device_gets_its_old_number_and_keeps_it(self):
        self.assertEqual(self.take(A, 1), NAT(1, 1))                  # nobody's saved address changes
        self.assertEqual(self.take(A, 1), NAT(1, 1))
        self.assertEqual(cp.of(A, 1), NAT(1, 1))
        self.assertEqual(self.take(A, 1, tenant=2), NAT(1, 1))        # another user starts the shared lab: the same port
        self.assertIsNone(cp.of(A, 2))

    def test_the_same_number_in_two_labs_of_one_user_gets_two_ports_and_both_stay(self):
        a, b = self.take(A, 1), self.take(B, 1)
        self.assertEqual(a, NAT(1, 1))
        self.assertNotEqual(a, b)
        self.assertGreaterEqual(b, NAT(16, 0))                         # above every user's block: no user's old number
        self.assertLess(b + cp.WEB_GAP, 65536)                         # its web port exists too
        self.assertEqual((self.take(A, 1), self.take(B, 1)), (a, b))   # kept: lab B's device did not take A's at a restart

    def test_devices_above_127_get_ports_and_every_port_is_one_devices(self):
        got = [self.take(A, n) for n in range(1, 256)] + [self.take(B, n) for n in range(1, 256)]
        self.assertEqual(len(set(got)), len(got))
        self.assertTrue(all(32768 <= p <= 65535 for p in got))
        self.assertEqual(got[126], NAT(1, 127))

    def test_a_running_devices_port_is_never_handed_to_another(self):
        # a device started before ports were kept runs on its old number; lab B's start must not take it
        b = self.take(B, 1, busy=[(NAT(1, 1), A, 1)])
        self.assertNotEqual(b, NAT(1, 1))
        self.assertEqual(cp.of(A, 1), NAT(1, 1))                       # adopted
        # a port the file kept for a stopped device, found held by a running one: the stopped one gets another at its start
        self.assertEqual(self.take(A, 9), NAT(1, 9))
        c = self.take(C, 5, busy=[(NAT(1, 9), C, 3)])
        self.assertIsNone(cp.of(A, 9))
        self.assertEqual((cp.of(C, 3), c), (NAT(1, 9), NAT(1, 5)))
        self.assertNotIn(self.take(A, 9), (NAT(1, 9), b, c))

    def test_a_deleted_devices_port_is_given_again_only_when_its_device_is_gone(self):
        self.take(A, 1)
        self.assertNotEqual(self.take(B, 1), NAT(1, 1))                # A still exists
        self.assertEqual(self.take(C, 1, gone=lambda lab, node: lab == A), NAT(1, 1))
        self.assertIsNone(cp.of(A, 1))
        broken = lambda lab, node: (_ for _ in ()).throw(OSError("cannot read"))
        self.assertNotEqual(self.take(A, 7, tenant=3, busy=[(NAT(3, 7), C, 7)], gone=broken), NAT(3, 7))

    def test_none_free_is_said_and_nothing_is_written_twice(self):
        with patch.object(cp, "range", lambda *a: [], create=True):
            self.take(A, 1)                                            # its own number is free: no search
            with self.assertRaisesRegex(ValueError, "no console port is free"):
                self.take(B, 1)
        self.assertIsNone(cp.of(B, 1))

    def test_a_table_that_cannot_be_written_hands_nothing_out(self):
        with patch.object(cp.placement, "save_json", side_effect=OSError(28, "No space left on device")):
            with self.assertRaisesRegex(ValueError, "could not be written.*No space"):
                self.take(A, 1)
        self.assertIsNone(cp.of(A, 1))

    def test_it_reads_back_after_a_restart_and_a_torn_file_falls_back_to_its_last_copy(self):
        a, b = self.take(A, 1), self.take(B, 1)
        self.take(C, 2)
        with open(cp.PATH, "w") as f:
            f.write('{"ports": {"aaa')                                  # a power cut mid-write without the rename
        cp._table = None                                                 # a restart
        self.assertEqual((cp.of(A, 1), cp.of(B, 1)), (a, b))            # the previous copy (.bak), one change older
        os.replace(cp.PATH, cp.PATH + ".gone")                           # read once: a later look never goes to the disk
        self.assertEqual((cp.of(A, 1), cp.of(B, 1)), (a, b))
        os.replace(cp.PATH + ".gone", cp.PATH)
        with open(cp.PATH + ".bak", "w") as f:
            f.write("x")
        cp._table = None
        self.assertEqual(self.take(B, 1, busy=[(b, B, 1)]), b)          # both torn: a running device keeps its port

    def test_a_port_handed_out_is_the_next_lookups_at_once(self):
        """Review of G step 3, item 2: lookups were cached by the file's mtime, read without the lock; a write in the same
        clock tick as a read left the older table in place, and the device's console was dialled on its old number."""
        self.take(A, 1)
        with patch.object(cp.placement, "load_json_state", side_effect=AssertionError("read again")):
            b = self.take(B, 1)
            self.assertEqual((cp.of(B, 1), cp.highest()), (b, b))

    def test_the_running_list_is_read_under_the_lock_and_a_running_port_is_never_reclaimed(self):
        """Review of G step 3, item 3: `busy` was read before the lock; meanwhile another start reclaimed a deleted lab's port
        P for X, and the stale entry then took P back from X in the file. And a device of a deleted lab that still runs
        keeps its port: it is not handed to another start while it runs."""
        seen = []
        busy = lambda: seen.append(cp._lock.locked()) or [(NAT(1, 1), A, 1)]
        gone = lambda lab, node: lab == A
        self.take(A, 1)
        b = self.take(B, 1, busy=busy, gone=gone)
        self.assertEqual((seen, cp.of(A, 1)), ([True], NAT(1, 1)))
        self.assertNotEqual(b, NAT(1, 1))                                # A's device still runs: its port stays its own
        self.assertEqual(self.take(C, 1, gone=gone), NAT(1, 1))          # stopped now: given again

    def test_two_starts_at_once_never_get_one_port(self):
        out, ts = [], [threading.Thread(target=lambda lab=lab: out.append(self.take(lab, 1))) for lab in (A, B, C) * 4]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(set(out)), 3)
        self.assertEqual(len(json.load(open(cp.PATH))["ports"]), 3)


if __name__ == "__main__":
    unittest.main()

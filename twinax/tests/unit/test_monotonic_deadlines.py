"""Audit M-52 (2026-12-04): the master's waits (a stop's confirmation, an earlier copy going, a member's first beat, a
move's steps) ran on the wall clock: an NTP step stretched or cut every one of them. In service they run on the
monotonic clock; a test's own clock still drives both."""
import os, sys, tempfile, time, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
from test_cluster_desired import Cluster  # noqa: E402  (imports cluster with its stand-in core)
import cluster, mover  # noqa: E402


class Deadlines(unittest.TestCase):
    def test_the_service_waits_on_the_monotonic_clock(self):
        with tempfile.TemporaryDirectory() as d, patch.object(cluster, "TWINAX_QEMU_DIR", "/nonexistent"):
            ctl = cluster.Controller(d)
            self.assertIs(ctl.clock, time.monotonic)
            self.assertIs(ctl.now, time.time)                  # timestamps stay wall-clock (reports, files, the UI)
            self.assertIs(mover.Mover(ctl).clock, time.monotonic)


class WithTestClock(Cluster):
    def test_a_test_clock_drives_the_deadlines(self):
        self.assertIs(self.ctl.clock, self.ctl.now)


if __name__ == "__main__":
    unittest.main()

import os, sys, threading, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import jobs  # noqa: E402


class Jobs(unittest.TestCase):
    def test_second_job_on_same_lab_is_refused_until_first_ends(self):
        j = jobs.Jobs()
        gate = threading.Event()
        j.start("lab1", "first", lambda st: gate.wait(2) and "done")
        with self.assertRaises(jobs.Busy):
            j.start("lab1", "second", lambda st: "x")
        j.start("lab2", "other lab", lambda st: "ok")                 # another lab is independent
        gate.set()
        for _ in range(50):
            if not j.state("lab1")["running"]:
                break
            time.sleep(0.02)
        self.assertEqual(j.state("lab1")["last"]["ok"], True)
        j.start("lab1", "second", lambda st: "x")                   # free again

    def test_failure_is_reported(self):
        j = jobs.Jobs()
        def boom(st):
            raise ValueError("disk full")
        j.start("l", "bad", boom)
        for _ in range(50):
            if not j.state("l")["running"]:
                break
            time.sleep(0.02)
        last = j.state("l")["last"]
        self.assertEqual((last["ok"], "disk full" in last["message"]), (False, True))


if __name__ == "__main__":
    unittest.main()

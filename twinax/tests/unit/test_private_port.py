"""Two VPCS starts at the same moment were given one private port (Ubuntu test master 12-06): never twice within its hold."""
import os, sys, threading, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
import launcher  # noqa: E402


class PrivatePort(unittest.TestCase):
    def test_starts_at_the_same_moment_get_different_ports(self):
        got, go = [], threading.Barrier(16)
        def pick():
            go.wait()
            got.append(launcher._any_free_port())
        ts = [threading.Thread(target=pick) for _ in range(16)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(set(got)), 16)

    def test_a_given_port_is_never_given_again_within_its_hold(self):
        import random
        first = launcher._any_free_port()
        seq = [first] + list(range(20000, 20064))
        with unittest.mock.patch.object(random, "sample", lambda *a: list(seq)):
            self.assertNotEqual(launcher._any_free_port(), first)


import unittest.mock  # noqa: E402
if __name__ == "__main__":
    unittest.main()

"""The console ports this server gives out (core.console_span; the members keep them away from outgoing connections).
Part 8 step 3: read from the accounts (it was EVE's run folders); review of step 3: a pod an admin fixed for an account in
shared_pods.json, owned by no account, counts too."""
import importlib.util, os, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))


def load_core():
    spec = importlib.util.spec_from_file_location("core_span_test", os.path.join(HERE, "..", "..", "core.py"))
    mod = importlib.util.module_from_spec(spec)
    with patch("os.makedirs"):
        spec.loader.exec_module(mod)
    return mod


class Span(unittest.TestCase):
    def setUp(self):
        self.core = load_core()
        self.users = {"a": {"username": "a", "pod": 1}, "b": {"username": "b", "pod": -1}}
        self.where = {}
        fake = types.SimpleNamespace(users=lambda: self.users,
                                     _where=lambda u: (self.where.get(u["username"], u.get("pod")), None))
        p = patch.dict("sys.modules", {"accounts": fake})
        p.start()
        self.addCleanup(p.stop)

    def top(self):
        lo, hi = self.core.console_span()
        self.assertEqual(lo, self.core.console_port(0, 0))
        return (hi + 1 - lo) // (self.core.console_port(1, 0) - self.core.console_port(0, 0))   # tenants covered

    def test_at_least_the_minimum_and_every_pod_an_account_works_in(self):
        self.assertEqual(self.top(), self.core.CONSOLE_TENANTS_MIN)
        self.users["c"] = {"username": "c", "pod": 40}
        self.assertEqual(self.top(), 41)
        del self.users["c"]
        self.where["b"] = 60                                  # fixed for b in shared_pods.json, no account owns it
        self.assertEqual(self.top(), 61)

    def test_unreadable_accounts_give_the_minimum(self):
        with patch.dict("sys.modules", {"accounts": types.SimpleNamespace(users=lambda: 1 / 0)}):
            self.assertEqual(self.top(), self.core.CONSOLE_TENANTS_MIN)


if __name__ == "__main__":
    unittest.main()

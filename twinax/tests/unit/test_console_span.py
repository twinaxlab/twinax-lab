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
        import consoleports
        return (hi + 1 - consoleports.POOL - lo) // (self.core.console_port(1, 0) - self.core.console_port(0, 0))   # tenants covered

    def test_at_least_the_minimum_and_every_pod_an_account_works_in(self):
        self.assertEqual(self.top(), self.core.CONSOLE_TENANTS_MIN)
        self.users["c"] = {"username": "c", "pod": 40}
        self.assertEqual(self.top(), 41)
        del self.users["c"]
        self.where["b"] = 60                                  # fixed for b in shared_pods.json, no account owns it
        self.assertEqual(self.top(), 61)

    def test_the_ports_handed_out_above_every_block_are_kept_away_before_any_is_given(self):
        """G step 3 live: the first port handed out above every user's block (34817) was already a connection's on the
        server, and the device did not start: the span covers POOL ports more from the start, and any port kept beyond."""
        import consoleports
        top = self.core.console_port(self.core.CONSOLE_TENANTS_MIN, 0)          # the first port handed out above every block
        with patch.object(consoleports, "highest", lambda: None):
            self.assertEqual(self.core.console_span()[1], top + consoleports.POOL - 1)
        with patch.object(consoleports, "highest", lambda: top + consoleports.POOL + 5):
            self.assertEqual(self.core.console_span()[1], top + consoleports.POOL + 5)
        with patch.object(consoleports, "highest", lambda: 70000):
            self.assertEqual(self.core.console_span()[1], 65535)

    def test_the_first_port_handed_out_above_every_block_is_inside_the_kept_span(self):
        """The fault itself, with no new name: live 12-23, 34817 was handed out past the span's end (34815 then)."""
        import consoleports
        first = self.core.console_port(self.core.CONSOLE_TENANTS_MIN, 0)       # the first port take() gives above every block
        with patch.object(consoleports, "highest", lambda: None):
            self.assertGreaterEqual(self.core.console_span()[1], first + 2)

    def test_a_port_handed_out_past_what_was_kept_away_is_kept_away_at_once(self):
        import consoleports
        asked = []
        host = types.SimpleNamespace(reserve_ports=lambda restore, lo, hi: asked.append((lo, hi)))
        lo, hi = self.core.console_span()
        self.core._kept_away[0] = hi                                            # what its start kept away
        with patch.dict("sys.modules", {"host": host}), patch.object(consoleports, "highest", lambda: hi + 40):
            self.core._keep_away(hi - 3)                                        # inside: nothing to do
            self.core._keep_away(hi + 40)
            self.core._keep_away(hi + 40)                                       # once
        self.assertEqual(asked, [(lo, hi + 40)])

    def test_unreadable_accounts_give_the_minimum(self):
        with patch.dict("sys.modules", {"accounts": types.SimpleNamespace(users=lambda: 1 / 0)}):
            self.assertEqual(self.top(), self.core.CONSOLE_TENANTS_MIN)


if __name__ == "__main__":
    unittest.main()

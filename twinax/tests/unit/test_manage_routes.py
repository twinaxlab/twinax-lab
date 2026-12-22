import importlib.util
import os
import re
import runpy
import sys
import types
import unittest
from unittest.mock import Mock, patch


LAUNCHER = os.path.join(os.path.dirname(__file__), "..", "..", "twinax.py")
sys.path.insert(0, os.path.dirname(LAUNCHER))          # the launcher's real helpers (linkstyle, cables): this file also runs alone
# the launcher's own list of feature modules, read from it: a copy here went stale (decc_routes, movein_routes were added)
# and this file then failed run alone, as the real modules loaded (12-11)
with open(LAUNCHER, encoding="utf-8") as _f:
    FEATURES = tuple(re.findall(r'"(\w+)"', re.search(r"for name in \((.*?)\):", _f.read(), re.S).group(1))) + ("enginetypes",)


class ManageRoutes(unittest.TestCase):
    def setUp(self):
        self.core = types.ModuleType("core")
        self.originals = {
            ("GET", "/admin/users"): Mock(),
            ("POST", "/admin/users"): Mock(),
            ("POST", "/admin/backups/restore"): Mock(),
        }
        self.core.EXTRA_ROUTES = dict(self.originals)
        self.core.main = Mock()
        self.core.recover = Mock()                      # a cut restore finished before the feature modules (Antigravity 5)
        self.core.ksm_startup = Mock()
        watchdog = types.ModuleType("watchdog")
        watchdog.start = Mock()
        modules = {name: types.ModuleType(name) for name in FEATURES}
        modules["enginetypes"].start = Mock()
        modules.update(core=self.core, watchdog=watchdog)
        with patch.dict(sys.modules, modules), patch.object(sys, "path", list(sys.path)):
            runpy.run_path(LAUNCHER)

    def test_a_shutdown_mark_left_by_a_soft_reboot_is_cleared_at_start(self):
        """Review 2 of part 5a, item 6: the mark outlived a soft-reboot (/run is kept) and every later crash read as a shutdown.
        The agent keeps it (Part 8: no device runs outside an agent)."""
        # run for real up to the agent's loop (audit 12-13, T-05: this was a check of the source's text)
        import tempfile
        from unittest.mock import MagicMock
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
        import twinax_agent, host as real_host
        mark = os.path.join(tempfile.mkdtemp(), "going")
        real_host.set_going("reboot", path=mark)
        self.assertTrue(os.path.exists(mark))
        fake_host = MagicMock()
        fake_host.set_going = lambda why: real_host.set_going(why, path=mark)
        seen = []

        class Loop:                                                                 # the agent's loop: where the start ends
            def __init__(self, d, launcher=None):
                seen.append(os.path.exists(mark))

            def settle_update(self):                                                # the agent starts it in a thread (twinax_agent main)
                pass

            def forever(self):
                pass
        with patch.object(twinax_agent, "host", fake_host), patch.object(twinax_agent, "Agent", Loop), \
                patch.object(twinax_agent, "build_launcher", MagicMock()), patch.object(twinax_agent, "reserve", MagicMock()), \
                patch.object(twinax_agent, "launcher_mod", MagicMock()), patch.object(twinax_agent.threading, "Thread", MagicMock()), \
                patch.object(twinax_agent.subprocess, "run", MagicMock()), patch.object(twinax_agent, "status", lambda: {"joined": True}), \
                patch.object(twinax_agent.pairing, "arch_ok", lambda: True), patch.object(twinax_agent, "state_dir", tempfile.mkdtemp), \
                patch.dict(sys.modules, {"selfwatch": MagicMock()}):
            twinax_agent.main(["run"])
        self.assertEqual(seen, [False])                                             # the mark was gone before the loop began

    def test_no_chat_or_call_routes(self):
        """F33, product rule "no chat or calls": the service no longer loads chat.py, so /chat and /call/* are unknown."""
        here = os.path.dirname(LAUNCHER)
        self.assertFalse(os.path.exists(os.path.join(here, "chat.py")))
        self.assertNotIn('"chat"', open(LAUNCHER, encoding="utf-8").read())
        self.assertFalse([k for k in self.core.EXTRA_ROUTES if k[1].startswith(("/chat", "/call/"))])

    def test_registered_admin_routes_have_identical_manage_handlers(self):
        for (method, path), handler in self.originals.items():
            with self.subTest(method=method, path=path):
                self.assertIs(self.core.EXTRA_ROUTES[(method, path)], handler)
                self.assertIs(self.core.EXTRA_ROUTES[(method, path.replace("/admin/", "/manage/", 1))], handler)

    def test_builtin_admin_routes_delegate_to_original_dispatch(self):
        for name in ("natcloud", "stop", "ksm", "fixpermissions"):
            with self.subTest(name=name):
                ctx = types.SimpleNamespace(handler=Mock(), q={}, body={"enable": True},
                                            user={"role": "user"}, cookie="cookie")
                handler = self.core.EXTRA_ROUTES[("POST", "/manage/" + name)]
                self.assertIs(handler(ctx), ctx.handler.route.return_value)
                ctx.handler.route.assert_called_once_with(
                    "POST", "/admin/" + name, ctx.q, ctx.body, ctx.user, ctx.cookie)

    def test_builtin_admin_routes_still_reject_non_admins(self):
        spec = importlib.util.spec_from_file_location("manage_test_core", os.path.join(
            os.path.dirname(LAUNCHER), "core.py"))
        core = importlib.util.module_from_spec(spec)
        with patch("os.makedirs"):
            spec.loader.exec_module(core)
        for name in ("natcloud", "stop", "ksm", "fixpermissions"):
            with self.subTest(name=name):
                ctx = types.SimpleNamespace(handler=object.__new__(core.H), q={}, body={},
                                            user={"role": "user"}, cookie="")
                with self.assertRaises(core.Fail) as error:
                    self.core.EXTRA_ROUTES[("POST", "/manage/" + name)](ctx)
                self.assertEqual(error.exception.code, 403)


if __name__ == "__main__":
    unittest.main()

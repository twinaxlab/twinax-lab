"""Duet's findings on configs, exports, moves and accounts (final audit, 12-26): one test per fault, red on the code before."""
import json, os, sys, tempfile, threading, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.join(HERE, "..", "..")
sys.path[:0] = [HERE, TOP, os.path.join(TOP, "agent")]
os.environ.setdefault("TWINAX_CLUSTER_TEST", "1")
import own_modules
OWN = own_modules.Own()
with patch("os.makedirs"):                      # core makes its folders at import
    import core
import cfgrunner, checks, cpumask, declare, labstore, policy, reapply
import test_cfgrunner as T
import test_declare as TD
setUpModule, tearDownModule = OWN.done()


class Console(unittest.TestCase):
    def read(self, *parts):
        con = cfgrunner.Console(None)
        for p in parts:
            con._feed(p)
        return con.buf

    def test_text_is_the_same_however_the_console_cuts_it(self):
        """B-301, B-302: "Tøyen" was kept as "T??yen", and a line end cut between two reads was an empty row."""
        for raw in ("hostname T\u00f8yen\r\n\r\nbanner \u00e9t\u00e9\r\n!\r\n".encode(), b"a\n\rb\n\rc\r\r\nd\re"):
            whole = self.read(raw)
            self.assertEqual(self.read(*(raw[i:i + 1] for i in range(len(raw)))), whole)
            for k in range(len(raw)):
                self.assertEqual(self.read(raw[:k], raw[k:]), whole)
        self.assertEqual(self.read(b"abc\xc3", b"\x1b[0m\xb8"), "abc\u00f8")

    def export(self, old):
        run = "# RouterOS\n/ppp secret\nadd name=ana secret=hidden1\n"
        dev, _ = T.device_for(T.EXPORT["mikrotik"], T.Clock())
        dev.running, dev.old = run, old
        lab = T.FakeLab(T.lab_tree({4: ("X", "mikrotik", "qemu")}))
        doors = T.Doors(clock=dev.clock, lab=lab, devices={4: dev}, up={4}, creds={"user": "admin"})
        r = cfgrunner.Runner(doors, sleep=lambda s: None, clock=dev.clock).export("/t.yaml", [4])["results"][0]
        self.assertEqual(r["result"], "exported", r)
        return cfgrunner.saved(lab.tree, 4), run

    def test_routeros_gives_its_secrets_on_version_7_and_6(self):
        """B-304: version 7 leaves every password out of `/export`; version 6 knows no `show-sensitive`."""
        for old in (False, True):
            got, run = self.export(old)
            self.assertEqual(got, run)

    def test_a_saved_config_in_latin_1_is_given(self):
        """B-303: it was never typed, and nothing said so."""
        lab = types.SimpleNamespace(tree=None)
        run = cfgrunner.Runner(types.SimpleNamespace(rel_of=lambda i: "/x", lab=lambda r: lab))
        import unl
        with patch.object(unl, "view", lambda t: {"nodes": {1: {"template": "viosl2"}}}), patch.object(cfgrunner, "boots_saved", lambda *a: True), \
                patch.object(cfgrunner, "saved", lambda *a: "banner \u00e9".encode("latin-1")):
            self.assertEqual(run._now("L", 1)[2], "banner \u00e9")
        self.assertEqual(run._type_in("L", 1, {}, [], "\0\1", 0, 1)["result"], "failed")      # not text at all: said, never typed


class Small(unittest.TestCase):
    def test_a_ceos_switch_gets_its_own_ping(self):
        """B-311."""
        self.assertEqual(checks.family_of({"template": "ceos", "type": "docker"}), "eos")

    def test_instructions_an_older_qemu_cannot_mask_stop_a_live_move(self):
        """B-114: they were on neither side, and the move was called safe."""
        base = "fpu sse sse2 avx avx2 aes".split()
        less = [{"cpu_vendor": "I", "cpu_flags": base}]
        for f in ("sha512", "avx_ifma", "avx_vnni_int8", "avx_ne_convert", "cmpccxadd"):
            self.assertEqual(cpumask.mask_for("I", base + [f], less), [])          # QEMU may not know the name: never on its line
            self.assertFalse(cpumask.ok_for(base + [f], [], base))
        self.assertEqual(cpumask.mask_for("I", base + ["rtm", "hle"], less), ["hle", "rtm"])
        self.assertTrue(cpumask.ok_for(base + ["constant_tsc"], [], base))             # the kernel's own words block nothing

    def test_a_capture_opened_in_wireshark_runs_as_long_as_the_pages_own(self):
        """B-210: it ended after five minutes without a word."""
        import l6g_routes
        with patch.object(l6g_routes, "_where", lambda h: ("h", False)), patch.dict(l6g_routes._tickets, clear=True):
            l6g_routes.r_capture_link(types.SimpleNamespace(user={"lab": "/x"}, body={"node": 1, "iface": 0}, handler=None, cookie="c"))
            l6g_routes.r_capture_link(types.SimpleNamespace(user={"lab": "/x"}, body={"node": 1, "iface": 0, "seconds": 60}, handler=None, cookie="c"))
            self.assertEqual([t["q"]["seconds"] for t in l6g_routes._tickets.values()], [str(core.MAX_CAPTURE_S), "60"])

    def test_a_reset_and_a_version_name_what_was_not_read(self):
        """B-308's siblings: core.not_read is what the CLI's set, a version and the page go by."""
        got = {"results": [{"node": 1, "name": "R1", "result": "exported"}, {"node": 2, "name": "R2", "result": "login", "reason": "it asks for a login"},
                           {"node": 3, "name": "R3", "result": "not_running"}]}
        self.assertEqual(core.not_read(got), ["R2 (it asks for a login)"])


class Account(unittest.TestCase):
    def test_an_account_with_running_devices_is_not_deleted(self):
        """B-110: its space went to the next new account, its devices with it."""
        from eveapi import api
        gone, up = [], [2]
        be = types.SimpleNamespace(pod_of=lambda n: 1, devices_up=lambda p: up[0], account_forget=lambda n, p: None,
                                   accounts=types.SimpleNamespace(delete=gone.append, user=lambda n: {"username": n}))
        c = types.SimpleNamespace(user={"username": "admin"}, be=be)
        r = api.users_delete(c, "anna")
        self.assertEqual((r["code"], gone), (409, []))
        up[0] = 0
        api.users_delete(c, "anna")
        self.assertEqual(gone, ["anna"])

    def test_who_joined_a_deleted_accounts_lab_leaves_its_space(self):
        """B-110: a pin of the {"pod": n} form stayed, onto the next new account."""
        with tempfile.TemporaryDirectory() as d, patch.object(core, "DATA", d), patch.object(core, "save_state", lambda: None), \
                patch.object(policy, "POLICY", os.path.join(d, "policy.json")), patch.object(policy, "fresh", side_effect=OSError("none")):
            p = os.path.join(d, "shared_pods.json")
            with open(p, "w") as f:
                json.dump({"teacher": {"pod": 1, "lab": "/a"}, "ben": 1, "eva": {"pod": 2, "lab": "/b"}, "ola": 2}, f)
            policy.forget_account("anna", "1")
            with open(p) as f:
                self.assertEqual(sorted(json.load(f)), ["eva", "ola"])


class Lab(unittest.TestCase):
    def test_a_hidden_bridge_of_three_is_a_network_to_apply(self):
        """B-111: a lab's own file could not be applied to it."""
        one = TD.BASE.replace("visibility: 1", "visibility: 0").replace(
            "{id: 0, name: e0/0, type: ethernet}\n        - {id: 16", "{id: 0, name: e0/0, type: ethernet, network_id: 1}\n        - {id: 16").split("  links:")[0]
        cur, new = labstore.parse(one).tree, labstore.parse(one.replace("ram: 1024", "ram: 2048", 1)).tree
        self.assertEqual(declare.plan(cur, cur), [])
        self.assertEqual([s[0] for s in declare.plan(cur, new)], ["change R1: ram"])
        off = labstore.parse(one.replace(", network_id: 1}", "}", 1)).tree
        steps = [s for s in declare.plan(off, cur) if s[0].startswith("plug")]
        self.assertTrue(steps)
        self.assertEqual(declare._resolve(steps[0][1][1], types.SimpleNamespace(tree=off))["network"], 1)

    def test_settings_kept_from_a_move_can_be_given_after_a_restart(self):
        """B-115: they were on disk and no button said so."""
        jobs = {}
        with tempfile.TemporaryDirectory() as d, patch.dict(reapply._kept, clear=True), patch.object(reapply, "_file", [None]):
            now = reapply.time.time()
            with open(os.path.join(d, "reapply.json"), "w") as f:
                json.dump([{"lab": "L", "node": 3, "cfg": {}, "at": now}, {"lab": "L", "node": 4, "cfg": {}, "at": now - 7 * 3600}], f)
            ctl = types.SimpleNamespace(dir=d, mover=types.SimpleNamespace(jobs=jobs, lock=threading.Lock(), now=lambda: now),
                                        placement=types.SimpleNamespace(member_of=lambda *a: "m1"))
            with patch.dict(sys.modules, {"live": types.ModuleType("live"), "placement": types.ModuleType("placement")}):
                reapply.register(types.SimpleNamespace(EXTRA_ROUTES={}), lambda: ctl)
        self.assertEqual([(k, j["state"], bool(j["notice"])) for k, j in jobs.items()], [(("L", 3), "done", True)])


if __name__ == "__main__":
    unittest.main()

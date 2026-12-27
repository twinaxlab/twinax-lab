"""Duet's last middle findings: what the install step could not fetch (N-102), NAT without dnsmasq (N-103), a cable's values the
kernel refused (N-104), a lab's address after a move (N-106), a router image taken for IOL (F-206), a former member (E-401),
the one-file installer's key (E-403), a simulated PC with one port (E-108)."""
import json, logging, os, subprocess, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
TOOLS = os.path.join(ROOT, "..", "tools")
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), ROOT, os.path.join(ROOT, "agent")]
import own_modules
OWN = own_modules.Own()
with patch("os.makedirs"):
    import core
    import deps, engine, hostnets, labs, labstore, linkend, net, outside, statuspool, store
setUpModule, tearDownModule = OWN.done()


class WhatIsMissing(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.state = os.path.join(self.t.name, "deps.json")

    def put(self, **r):
        with open(self.state, "w") as f:
            json.dump({"at": 1000, "installed": [], "not_offered": [], "failed": [], **r}, f)

    def test_it_is_said_and_tried_again(self):
        ran = []
        go = lambda t: deps.again(self.state, lambda: t, lambda cmd: ran.append(cmd) or (0, ""))
        self.assertEqual((deps.note(self.state), go(9e9)), ("", False))              # no record yet
        self.put(installed=["zstd"])
        self.assertEqual((deps.note(self.state), go(9e9)), ("", False))              # nothing missing
        self.put(failed=["qemu-system-x86: could not resolve deb.debian.org", "crun: the same"])
        self.assertIn("Not installed on this machine: qemu-system-x86, crun.", deps.note(self.state))
        self.assertNotIn("resolve", deps.note(self.state))
        self.assertEqual([go(1000 + 60), go(1000 + 3700)], [False, True])
        self.assertIn("twinax-agent-deps.service", ran[0])
        self.put(not_offered=["spice: qemu-spice not offered by x 1"])
        self.assertEqual([go(1000 + 3700), go(1000 + 90000)], [False, True])         # a name nobody offers: once a day

    def test_server_status_names_the_machine(self):
        m = types.SimpleNamespace(id="m1", name="lab-pc", state="healthy", last_seen=1, res={}, caps={"deps": {"failed": ["crun: no"], "not_offered": []}})
        self.assertTrue(statuspool.machine(m, True)["missing"])
        m.caps = {"deps": None}
        self.assertFalse(statuspool.machine(m, True)["missing"])


class NatWithoutItsProgram(unittest.TestCase):
    def test_the_reason_is_said_and_the_switch_is_taken_back(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        d = t.name
        c = outside.Clouds(lambda cmd: (0, ""), sysfs=d, state_dir=d + "/s", proc=d + "/proc", cards_of=lambda: [], spawn=lambda u, a: False,
                           stop=lambda u: None)
        c.settings, c.lease_dir, c.run_dir = d + "/nat.json", d + "/l", d + "/r"
        c._dns, c._forward_on, c._fw, c._bridge, c._addr = lambda: ["1.1.1.1"], lambda: "", lambda *a: True, lambda *a: True, lambda *a: True
        for was in (False, True):
            with patch.object(core, "_nat_cloud", lambda: c), patch.object(outside.shutil, "which", lambda n: None), \
                    patch.dict(core.settings, {"natcloud": was, "nat_block_lan": True}), self.assertRaises(core.Fail) as e:
                core.nat_set(True, False)
            self.assertIn("dnsmasq", e.exception.msg)
            with open(c.settings) as f:
                self.assertEqual(json.load(f), {"block_lan": True, "enabled": was})

    def test_the_picker_says_it_cannot_be_used(self):
        for there in (True, False):
            with patch.object(hostnets.shutil, "which", lambda n: there and "/usr/sbin/" + n), patch.object(outside, "cards", lambda *a: []):
                row = next(r for r in hostnets.list(addr=dict, state=os.devnull) if r["id"] == "nat")
            self.assertEqual((row["usable"], "dnsmasq" in row["detail"]), (there, not there))


class CableNotApplied(unittest.TestCase):
    def test_the_machines_answer_reaches_the_cable(self):
        def tc(cmd):
            return (2, "Error: Specified qdisc kind is unknown.") if "netem" in cmd else (0, "")
        n = net.Net.__new__(net.Net)
        n.run = tc
        cond = linkend.check({"delay_ms": 100}, None)
        entry = {"lab": "L", "node": 1, "type": "vpcs", "ports": [{"iface": 0, "link": {"stopped": False, "down": False, "conditioning": cond}}]}
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.assertEqual(n.apply_links(entry), {})
        why = n.link_bad[("L", 1)][0]
        self.assertIn("kernel lacks the module", why)
        view = {"id": "L", "nodes": {1: {"interfaces": {0: {"network_id": 1}}}, 2: {"interfaces": {0: {"network_id": 1}}}},
                "networks": {1: {"id": 1, "visibility": 0}}}
        got = core.link_runtime(view, "L", {"1": {"links_bad": {"0": why}}})
        self.assertEqual({got[(1, 0)]["not_applied"], got[(2, 0)]["not_applied"]}, {why})      # both ends of the cable say it
        self.assertNotIn("not_applied", core.link_runtime(view, "L", {})[(1, 0)])
        n.run = lambda cmd: (0, "")
        with patch.object(linkend, "verify", lambda *a: True):
            n.apply_links(entry)
        self.assertEqual(n.link_bad[("L", 1)], {})                                    # applied since: nothing is said any more


class AfterAMove(unittest.TestCase):
    def test_a_lab_is_found_at_its_new_place_at_once(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        d = t.name + "/labs"
        os.makedirs(d + "/sub")
        lid = "11111111-2222-3333-4444-555555555555"
        with open(d + "/a.yaml", "w") as f:
            f.write(f"version: 1\nid: {lid}\nname: a\n")
        self.addCleanup(core._labids.update, at=0, map={}, all={})
        self.addCleanup(engine.forget_all)
        core._labids.update(at=0, map={}, all={})
        with patch.object(core, "LABS", d), patch.object(core, "DATA", t.name), patch.object(labs, "need_stopped", lambda p: None), \
                patch.object(labs, "LABS", d, create=True):
            self.assertEqual(core.lab_paths()[lid], "/a.yaml")
            labs.move_to(d + "/a.yaml", "/sub", "b")
            self.assertEqual(core.lab_paths()[lid], "/sub/b.yaml")


class RouterImageForIol(unittest.TestCase):
    def test_only_a_program_for_x86_is_an_iol_image(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        elf = lambda data, machine: b"\x7fELF" + bytes([1, data, 1]) + bytes(9) + b"\x02\x00" + machine
        for head, ok in ((elf(1, b"\x03\x00"), True), (elf(1, b"\x3e\x00"), True), (elf(2, b"\x00\x08"), False), (b"PK\x03\x04" + bytes(30), False), (b"", False)):
            p = os.path.join(t.name, "i.bin")
            with open(p, "wb") as f:
                f.write(head + bytes(20) if head else head)
            self.assertEqual(store.not_iol(p) == "", ok, head)
        self.assertIn("Dynamips", store.not_iol(p))


class Packages(unittest.TestCase):
    def test_a_former_member_is_told_what_it_can_do(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        a = t.name + "/agent"
        os.makedirs(a)
        for f, text in (("ca.pem", "x"), ("master.json", '{"m": "203.0.113.9"}')):
            with open(os.path.join(a, f), "w") as fh:
                fh.write(text)
        run = lambda b: subprocess.run(["sh", os.path.join(TOOLS, "build-master", "preinst"), "install"], capture_output=True, text=True, env={
            **os.environ, "TWINAX_AGENT_DIR": a, "TWINAX_AGENT_BIN": b, "TWINAX_EVE_ROOT": t.name + "/none", "TWINAX_SYSTEMD_RUN": t.name, "TWINAX_DATA": t.name})
        gone, there = run(t.name + "/no"), run("/bin/sh")
        self.assertEqual((gone.returncode, there.returncode), (1, 1))
        self.assertIn(f"sudo rm {a}/ca.pem", gone.stderr)
        self.assertNotIn("unpair", gone.stderr)
        self.assertIn("twinax-agent unpair", there.stderr)
        os.remove(a + "/ca.pem")                                                       # what it says to do is enough
        self.assertEqual(run(t.name + "/no").returncode, 0)

    def test_the_one_file_installer_brings_the_key_and_adds_it_first(self):
        with open(os.path.join(TOOLS, "build-bundles.sh")) as f:
            self.assertIn('cp "$DIST/twinax-rpm-key.asc" "$T/in/"', f.read())
        with open(os.path.join(TOOLS, "bundle-head.sh")) as f:
            head = f.read()
        self.assertLess(head.index("@SUM@"), head.index("rpm --import"))               # only from a file whose sum was right
        self.assertLess(head.index("rpm --import"), head.index("dnf install"))


class OnePort(unittest.TestCase):
    def test_a_simulated_pc_cabled_on_its_second_card_comes_on_its_one_port(self):
        from movein import netlab
        from movein.gns3lab import _ports
        pc = {"type": "vpcs", "template": "vpcs", "ethernet": 1, "interfaces": {}}
        notes = []
        netlab.wire({"H": pc}, {"H": [("link-1", "eth1"), ("link-2", "eth2")]}, _ports, notes)
        self.assertEqual((pc["ethernet"], pc["interfaces"]), (1, {"0": "link-1"}))
        self.assertIn("link 2 was not brought", "\n".join(notes))


if __name__ == "__main__":
    unittest.main()

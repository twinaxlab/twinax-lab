"""Plan 5 agent pieces: the resolved machine type, `-incoming defer`, a fresh overlay for the target, the measured sync rate."""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
import caps, launcher, twinax_agent  # noqa: E402

HELP = """Supported machines are:
pc                   Standard PC (i440FX + PIIX, 1996) (alias of pc-i440fx-8.2)
pc-i440fx-8.2        Standard PC (i440FX + PIIX, 1996) (default)
pc-i440fx-7.0        Standard PC (i440FX + PIIX, 1996)
q35                  Standard PC (Q35 + ICH9, 2009) (alias of pc-q35-8.2)
"""
RES = lambda n: caps.resolve_machine(n, HELP)      # noqa: E731


class Pin(unittest.TestCase):
    def test_alias_becomes_the_versioned_type(self):
        self.assertEqual(RES("pc"), "pc-i440fx-8.2")
        self.assertEqual(RES("q35"), "pc-q35-8.2")
        self.assertEqual(RES("pc-i440fx-7.0"), "pc-i440fx-7.0")                         # already concrete: untouched
        self.assertEqual(caps.resolve_machine("pc", ""), "pc")                          # no help text: left as it is (and then never live)

    def test_distribution_alias_prefers_the_upstream_spelling(self):
        h = "pc  Ubuntu (alias of pc-i440fx-noble)\npc  Standard (alias of pc-i440fx-8.2)\n"
        self.assertEqual(caps.resolve_machine("pc", h), "pc-i440fx-8.2")

    def test_options_forms(self):
        self.assertEqual(launcher.pin_machine(["-machine", "type=pc,accel=kvm", "-cpu", "host"], RES), (["-machine", "type=pc-i440fx-8.2,accel=kvm", "-cpu", "host"], "pc-i440fx-8.2"))
        self.assertEqual(launcher.pin_machine(["-M", "pc"], RES)[0], ["-M", "pc-i440fx-8.2"])
        self.assertEqual(launcher.pin_machine(["-machine", "accel=kvm"], RES)[0], ["-machine", "type=pc-i440fx-8.2,accel=kvm"])
        toks, m = launcher.pin_machine(["-cpu", "host"], RES)                          # none given: the default is added, pinned
        self.assertEqual((toks[-2:], m), (["-machine", "type=pc-i440fx-8.2"], "pc-i440fx-8.2"))

    def entry(self, **kw):
        return {"lab": "9858adcd-4628-4df5-a179-9106e3c27500", "node": 2, "name": "sw", "ram": 512, "cpu": 1, "console_port": 32900, "ports": [],
                "qemu": {"arch": "x86_64", "options": "-machine type=pc,accel=kvm", "disks": [{"file": "hda.qcow2", "if": "ide", "index": 0, "cdrom": False}]}, **kw}

    def test_command_pins_and_waits_for_the_stream_only_when_asked(self):
        e = self.entry()
        plain = launcher.qemu_command(e, {"hda.qcow2": "/o.qcow2"}, "/w")
        self.assertEqual(plain[plain.index("-machine") + 1], "type=pc,accel=kvm,smm=off")      # no resolver given: the type as the template wrote it
        self.assertNotIn("-incoming", plain)
        pinned = launcher.qemu_command(e, {"hda.qcow2": "/o.qcow2"}, "/w", RES, incoming=True)
        self.assertEqual(pinned[pinned.index("-machine") + 1], "type=pc-i440fx-8.2,accel=kvm,smm=off")
        self.assertEqual(pinned[pinned.index("-incoming") + 1], "defer")

    def test_a_live_moves_target_starts_with_the_sources_machine_type(self):
        d = tempfile.mkdtemp()
        calls = []

        def run(cmd, timeout=30):
            calls.append(cmd)
            return (0, HELP) if cmd[1:3] == ["-machine", "help"] else (0, "")
        class Cache:
            def ensure(self, kind, image, files):
                return {"hda.qcow2": os.path.join(d, "base.qcow2")}
        L = launcher.Launcher(d, Cache(), run=run, net=type("N", (), {"wire": lambda s, e, m: True, "sweep": lambda s, k: None})(),
                              port_free=lambda p: True, port_open=lambda p: False, threaded=False)
        L._launch(("9858adcd-4628-4df5-a179-9106e3c27500", 2), self.entry(type="qemu", image="x", incoming=True, machine="pc-i440fx-7.0"))
        self.assertEqual(L.report()[0]["machine"], "pc-i440fx-7.0")                    # not this QEMU's latest (8.2)
        self.assertTrue(any("type=pc-i440fx-7.0" in " ".join(c) for c in calls if c[0] == "systemd-run"))

    def test_network_cards_get_one_rom_size_where_qemu_takes_it(self):
        e = self.entry(ports=[{"iface": 0, "mac": "50:00:00:02:00:00"}], qemu={**self.entry()["qemu"], "nic": "virtio-net-pci"})
        cmd = launcher.qemu_command(e, {"hda.qcow2": "/o.qcow2"}, "/w", RES, romsize=launcher.ROMSIZE)
        self.assertIn("virtio-net-pci,netdev=nt0,mac=50:00:00:02:00:00,romsize=1048576", cmd)
        cmd = launcher.qemu_command(e, {"hda.qcow2": "/o.qcow2"}, "/w", RES)
        self.assertIn("virtio-net-pci,netdev=nt0,mac=50:00:00:02:00:00", cmd)                  # a QEMU without romsize: as before
        for out, want in (("  romsize=<uint32>  -  (default: 4294967295)\n", launcher.ROMSIZE), ("  mac=<str>\n", None)):
            L = launcher.Launcher(tempfile.mkdtemp(), None, run=lambda cmd, timeout=30, o=out: (0, o), threaded=False)
            self.assertEqual((L.rom_size("x86_64", "e1000"), L.rom_size("x86_64", "e1000")), (want, want))

    def test_a_live_moves_target_takes_the_sources_rom_size_exactly(self):
        """Review 12-07 item 2: a target always gave its cards 1 MiB ROMs, so a source started by an agent before that
        change (its distribution's ROMs) was refused ("Size mismatch") on every live move between versions."""
        def launched(**kw):
            d = tempfile.mkdtemp()
            calls = []
            def run(cmd, timeout=30):
                calls.append(cmd)
                if cmd[1:3] == ["-machine", "help"]:
                    return 0, HELP
                if cmd[1:3] == ["-device", "e1000,help"]:
                    return 0, "  romsize=<uint32>  -  (default: 4294967295)\n"
                return 0, ""
            class Cache:
                def ensure(self, kind, image, files):
                    return {"hda.qcow2": os.path.join(d, "base.qcow2")}
            L = launcher.Launcher(d, Cache(), run=run, net=type("N", (), {"wire": lambda s, e, m: True, "sweep": lambda s, k: None})(),
                                  port_free=lambda p: True, port_open=lambda p: False, threaded=False)
            if "knows" in kw:
                L.master_knows = set(kw.pop("knows"))
            L._launch(("9858adcd-4628-4df5-a179-9106e3c27500", 2), self.entry(type="qemu", image="x", **kw))
            unit = " ".join(next(c for c in calls if c[0] == "systemd-run"))
            return L.report()[0].get("romsize", 0), "romsize=" in unit
        port = [{"iface": 0, "mac": "50:00:00:02:00:00"}]
        self.assertEqual(launched(ports=port), (launcher.ROMSIZE, True))                             # its own start: one size
        self.assertEqual(launched(ports=port, incoming=True, romsize=0), (0, False))                 # from an older agent: none
        self.assertEqual(launched(ports=port, incoming=True, romsize=launcher.ROMSIZE), (launcher.ROMSIZE, True))
        self.assertEqual(launched(ports=port, incoming=True), (0, False))                            # absent means none
        # audit 12-08, M55: under a server from before the explicit size (its list says nothing of what it passes on) the
        # agent starts devices as that server's agents did, so a live move between two such agents finds the same ROMs
        self.assertEqual(launched(ports=port, knows=[]), (0, False))
        self.assertEqual(launched(ports=port, knows=["romsize"]), (launcher.ROMSIZE, True))

    def test_unit_reports_the_machine_it_runs_with(self):
        d = tempfile.mkdtemp()
        calls = []

        def run(cmd, timeout=30):
            calls.append(cmd)
            if cmd[1:3] == ["-machine", "help"]:
                return 0, HELP
            return 0, ""
        class Cache:
            def ensure(self, kind, image, files):
                return {"hda.qcow2": os.path.join(d, "base.qcow2")}
        L = launcher.Launcher(d, Cache(), run=run, net=type("N", (), {"wire": lambda s, e, m: True, "sweep": lambda s, k: None})(),
                              port_free=lambda p: True, port_open=lambda p: False, threaded=False)
        e = self.entry(type="qemu", image="x")
        L._launch(("9858adcd-4628-4df5-a179-9106e3c27500", 2), e)
        self.assertEqual(L.report()[0]["machine"], "pc-i440fx-8.2")
        self.assertTrue(any("pc-i440fx-8.2" in " ".join(c) for c in calls if c[0] == "systemd-run"))

    def test_the_target_overlay_is_always_fresh_and_abort_removes_everything(self):
        d = tempfile.mkdtemp()
        runs = []
        L = launcher.Launcher(d, None, run=lambda cmd, timeout=30: (runs.append(cmd), (0, '{"format": "qcow2"}'))[1], net=type("N", (), {})(), threaded=False)
        wd = L.workdir("9858adcd-4628-4df5-a179-9106e3c27500", 2)
        os.makedirs(wd)
        old = os.path.join(wd, "hda.qcow2")
        open(old, "w").write("stale")
        L._overlay(wd, "hda.qcow2", "/base", None, {"incoming": True})
        self.assertFalse(os.path.exists(old))                                           # a stale overlay would survive the disk mirror
        self.assertIn("create", [c for c in runs if c[0] == "qemu-img"][-1])
        L.states[("9858adcd-4628-4df5-a179-9106e3c27500", 2)] = {"state": "running"}
        L.abort_incoming("9858adcd-4628-4df5-a179-9106e3c27500", 2)
        self.assertFalse(os.path.exists(wd))
        self.assertEqual(L.states, {})
        self.assertIn(["systemctl", "stop", "twinax-9858adcd-2.service"], runs)

    def test_a_handed_over_device_gets_no_last_sync(self):
        L = launcher.Launcher(tempfile.mkdtemp(), None, run=lambda c, timeout=30: (0, ""), net=type("N", (), {})())
        got = []
        L.before_stop = lambda *k, **kw: got.append(k)
        L.skip_final.add(("9858adcd", 2))
        L._last_sync(("9858adcd", 2))
        L._last_sync(("9858adcd", 3))
        self.assertEqual(got, [("9858adcd", 3)])


class Rate(unittest.TestCase):
    def agent(self):
        d = tempfile.mkdtemp()
        open(os.path.join(d, "id"), "w").write("sat1")
        L = type("Lk", (), {"post": lambda s, p, b: {}, "rate_test": lambda s, n: 50 << 20})()
        return twinax_agent.Agent(d, link=L, launcher=None)

    def test_version_and_default_cap(self):
        self.assertRegex(twinax_agent.VERSION, r"^\d+\.\d+(\.\d+)?$")
        a = self.agent()
        self.assertEqual(a.sync_rate(), twinax_agent.SYNC_RATE_BPS)                       # not measured yet

    def test_cap_follows_the_measured_path_and_is_smoothed(self):
        a = self.agent()
        a.measure_path()
        self.assertEqual(a.path_bps, 50 << 20)
        self.assertEqual(a.sync_rate(), int((50 << 20) * twinax_agent.SYNC_SHARE))
        a.rate_at = -1e9
        a.link.rate_test = lambda n: 10 << 20
        a.measure_path()
        self.assertEqual(a.path_bps, 30 << 20)                                          # half old, half new
        a.path_bps = 100 << 10
        self.assertEqual(a.sync_rate(), twinax_agent.RATE_MIN_BPS)                        # a very slow link still gets a trickle
        a.path_bps = 5 << 30
        self.assertEqual(a.sync_rate(), twinax_agent.RATE_MAX_BPS)

    def test_heartbeat_carries_the_rate(self):
        a = self.agent()
        a.measure_path()
        sent = []
        a.link.post = lambda p, b: (sent.append(b), {})[1]
        a.heartbeat()
        self.assertEqual(sent[0]["path_bps"], 50 << 20)
        self.assertEqual(sent[0]["version"], twinax_agent.VERSION)

    def test_master_ok(self):
        a = self.agent()
        a.results.extend([True, True, False, False, False, False, False])
        self.assertFalse(a.master_ok())
        a.results.append(True)
        self.assertTrue(a.master_ok())


if __name__ == "__main__":
    unittest.main()

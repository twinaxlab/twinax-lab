import json, os, shutil, sys, tempfile, threading, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", "agent"))     # clusterspec loads the agent's l6g_firmware (as core.py does)
import clusterspec, devtypes

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "templates")
LAB = "9858adcd-0000-4000-8000-000000000001"


def store(shipped=None):
    d = tempfile.mkdtemp()
    sh = os.path.join(d, "shipped")
    os.makedirs(sh)
    for tid, body in (shipped or {}).items():
        json.dump(body, open(f"{sh}/{tid}.json", "w"))
    return devtypes.Store(os.path.join(d, "engine"), sh)


class Layers(unittest.TestCase):
    def test_merge_order_and_lists_replaced_whole(self):
        m = devtypes.merge({"a": {"x": 1, "y": 1}, "l": [1, 2], "g": 1}, {"a": {"y": 2}, "l": [3]}, {"a": {"z": 3}})
        self.assertEqual(m, {"a": {"x": 1, "y": 2, "z": 3}, "l": [3], "g": 1})

    def test_local_field_is_the_altered_mark_and_wins(self):
        s = store({"sw": {"kind": "switch", "limits": {"ram": 512, "cpu": 1}}})
        self.assertEqual(s.altered("sw"), [])
        s.set_local("sw", "limits.ram", 2048)
        self.assertEqual(s.get("sw")["limits"], {"ram": 2048, "cpu": 1})
        self.assertEqual(s.altered("sw"), ["limits.ram"])
        json.dump({"kind": "switch", "limits": {"ram": 768, "cpu": 2}}, open(f"{s.shipped}/sw.json", "w"))      # a shipped update
        self.assertEqual(s.get("sw")["limits"], {"ram": 2048, "cpu": 2})
        s.unset_local("sw", "limits.ram")
        self.assertEqual(s.get("sw")["limits"]["ram"], 768)
        self.assertEqual(s.altered("sw"), [])
        self.assertFalse(os.path.exists(f"{s.local}/sw.json"))

    def test_local_field_the_shipped_file_no_longer_has(self):
        s = store({"sw": {"kind": "switch", "old": {"a": 1}}})
        s.set_local("sw", "old.a", 5)
        json.dump({"kind": "switch"}, open(f"{s.shipped}/sw.json", "w"))
        self.assertEqual(s.get("sw")["old"], {"a": 5})

    def test_unknown_and_bad_ids(self):
        s = store()
        self.assertIsNone(s.get("nope"))
        self.assertIsNone(s.get("../etc/passwd"))
        with self.assertRaises(ValueError):
            s.set_local("../x", "a", 1)

    def test_shipped_only_type(self):
        s = store({"twinax-host": {"kind": "host", "builder": "twinax"}})
        self.assertEqual(s.get("twinax-host"), {"kind": "host", "builder": "twinax", "id": "twinax-host"})
        self.assertEqual(s.ids(), ["twinax-host"])

    def test_the_shipped_files_load(self):
        s = devtypes.Store(tempfile.mkdtemp())
        self.assertIn("viosl2", s.ids())
        for tid in s.ids():
            t = s.get(tid)
            self.assertIn(t["kind"], devtypes.KINDS, tid)
            self.assertNotIn("password", json.dumps(t).lower(), tid)


class Generate(unittest.TestCase):
    def tpl(self):
        d = tempfile.mkdtemp()
        for f in os.listdir(FIX):
            shutil.copy(os.path.join(FIX, f), d)
        return d

    def test_one_type_per_template_with_its_fingerprint(self):
        s, d = store(), self.tpl()
        r = devtypes.generate(s, [d])
        self.assertEqual(sorted(r["written"]), ["docker", "fw", "iol", "viosl2"])
        g = s.layers("viosl2")["generated"]
        self.assertEqual(g["source"]["template"], f"{d}/viosl2.yml")
        self.assertEqual(len(g["source"]["fingerprint"]), 64)
        self.assertEqual((g["node_type"], g["kind"], g["interfaces"], g["limits"]), ("qemu", "switch", {"default": 8}, {"ram": 1024, "cpu": 1}))
        self.assertNotIn("qemu_options", json.dumps(g))                 # run options are never copied out of the template
        self.assertEqual(s.layers("fw")["generated"]["kind"], "firewall")
        self.assertEqual(s.layers("fw")["generated"]["interfaces"], {"default": 4, "names": ["mgmt"], "rule": "port{1}"})
        self.assertEqual(devtypes.generate(s, [d])["unchanged"], ["docker", "fw", "iol", "viosl2"])

    def test_without_the_old_templates_every_own_definition_gives_a_type(self):
        """Second pass P-28: without EVE's templates nothing was generated, and only the 29 families with a shipped type
        file had a kind and port names in the engine API; the others were "host" with one port."""
        import devdefs
        s = store()
        r = devtypes.generate_defs(s, devdefs.names(), lambda n: devdefs.get(n, "GenuineIntel"))
        self.assertEqual(r["errors"], {})
        self.assertGreater(len(r["written"]), 29)
        g = s.layers("viosl2")["generated"]
        self.assertEqual((g["node_type"], g["kind"]), ("qemu", "switch"))
        self.assertEqual(g["source"]["template"], "devices/viosl2.yaml")
        self.assertEqual(s.layers("vios")["generated"]["kind"], "router")
        self.assertEqual(sorted(devtypes.generate_defs(s, devdefs.names(), lambda n: devdefs.get(n, "GenuineIntel"))["unchanged"]),
                         sorted(r["written"]))                                  # unchanged definitions: left alone

    def test_a_changed_template_rebuilds_only_the_derived_parts(self):
        s, d = store({"viosl2": {"readiness": {"pattern": "x"}}}), self.tpl()
        devtypes.generate(s, [d])
        s.set_local("viosl2", "limits.ram", 2048)
        before = {t: s.layers(t)["generated"] for t in ("iol", "docker", "fw")}
        fp = s.layers("viosl2")["generated"]["source"]["fingerprint"]
        txt = open(f"{d}/viosl2.yml").read().replace("ethernet: 8", "ethernet: 16")
        open(f"{d}/viosl2.yml", "w").write(txt)
        r = devtypes.generate(s, [d])
        self.assertEqual(r["written"], ["viosl2"])
        t = s.get("viosl2")
        self.assertEqual(t["interfaces"]["default"], 16)
        self.assertNotEqual(t["source"]["fingerprint"], fp)
        self.assertEqual((t["readiness"], t["limits"]["ram"]), ({"pattern": "x"}, 2048))        # twinax-owned and altered fields kept
        self.assertEqual(before, {t: s.layers(t)["generated"] for t in ("iol", "docker", "fw")})

    def test_a_broken_template_does_not_stop_the_others(self):
        s, d = store(), self.tpl()
        open(f"{d}/bad.yml", "w").write("type: [unclosed\n")
        open(f"{d}/list.yml", "w").write("- a\n- b\n")
        r = devtypes.generate(s, [d])
        self.assertEqual(sorted(r["errors"]), ["bad", "list"])
        self.assertIn("error", s.layers("bad")["generated"]["source"])
        self.assertEqual(s.layers("iol")["generated"]["node_type"], "iol")

    def test_first_folder_wins_and_missing_folder_is_skipped(self):
        s, d1, d2 = store(), self.tpl(), self.tpl()
        os.unlink(f"{d1}/iol.yml")
        devtypes.generate(s, ["/nonexistent", d1, d2])
        self.assertEqual(s.layers("viosl2")["generated"]["source"]["template"], f"{d1}/viosl2.yml")
        self.assertEqual(s.layers("iol")["generated"]["source"]["template"], f"{d2}/iol.yml")

    def test_two_at_once_leave_whole_files(self):
        s, d = store(), self.tpl()
        ts = [threading.Thread(target=devtypes.generate, args=(s, [d])) for _ in range(6)]
        [t.start() for t in ts]; [t.join() for t in ts]
        for tid in ("docker", "fw", "iol", "viosl2"):
            self.assertEqual(s.layers(tid)["generated"]["source"]["template"], f"{d}/{tid}.yml")
        self.assertEqual([f for f in os.listdir(s.gen) if f.startswith(".tmp-")], [])


class Names(unittest.TestCase):
    def test_rules(self):
        n = devtypes.iface_names
        self.assertEqual(n({"interfaces": {"rule": "Gi{slot}/{port}", "group": 4}}, 6), ["Gi0/0", "Gi0/1", "Gi0/2", "Gi0/3", "Gi1/0", "Gi1/1"])
        self.assertEqual(n({"interfaces": {"rule": "Gi0/{port}"}}, 2), ["Gi0/0", "Gi0/1"])
        self.assertEqual(n({"interfaces": {"names": ["mgmt"], "rule": "port{1}"}}, 3), ["mgmt", "port2", "port3"])
        self.assertEqual(n({"interfaces": {"rule": "p1/1/{1-48}"}}, 2), ["p1/1/1", "p1/1/2"])
        self.assertEqual(n({"interfaces": {"rule": "eth{0}"}}, 2), ["eth0", "eth1"])
        self.assertEqual(n({}, 2), ["eth0", "eth1"])
        self.assertEqual(n(None, 0), [])


def view(**nodes):
    return {"nodes": {i: n for i, n in nodes.items()}, "networks": {}}


VIOS = {"name": "SW", "type": "qemu", "template": "viosl2", "image": "viosl2-15.2", "cpu": "1", "ram": "1024", "ethernet": "4", "console": "telnet",
        "interfaces": {}}
FILES = lambda kind, image: [("virtioa.qcow2", 44938752)]
TPL = {"options": {"qemu_arch": {"value": "x86_64"}, "qemu_options": {"value": "-machine type=pc,accel=kvm -cpu host"}, "qemu_nic": {"value": "e1000"}}}


class Resolve(unittest.TestCase):
    def setUp(self):
        self.s = devtypes.Store(tempfile.mkdtemp())                     # the real shipped files
        devtypes.generate(self.s, [FIX])

    def res(self, node, member="master", nid=2):
        v = {"nodes": {nid: node}, "networks": {}}
        return devtypes.resolve(self.s, LAB, v, nid, 1, TPL, 32898, {str(nid): member}, lambda m: "10.0.0.2", FILES), v

    def test_member_bound_spec_is_todays_spec_plus_the_engine_block(self):
        got, v = self.res(VIOS, "m1")
        old = clusterspec.build(LAB, v, 2, 1, TPL, 32898, {"2": "m1"}, lambda m: "10.0.0.2", FILES)
        self.assertEqual({k: got[k] for k in old}, old)
        self.assertEqual(set(got) - set(old), {"engine"})
        self.assertEqual(got["engine"], {"type": "viosl2", "kind": "switch", "builder": "twinax", "machine": "m1",
                                         "interfaces": ["Gi0/0", "Gi0/1", "Gi0/2", "Gi0/3"], "readiness": r"Press RETURN to get started|initial configuration dialog\? \[yes/no\]", "login_family": "ios",
                                         "graceful": False})                  # no type says it honours the power button unless its file does

    def test_vpcs_on_a_member(self):
        node = {"name": "PC", "type": "vpcs", "template": "vpcs", "ethernet": "1", "interfaces": {}}
        got, v = self.res(node, "m1")
        old = clusterspec.build(LAB, v, 2, 1, {}, 32898, {"2": "m1"}, lambda m: "10.0.0.2", FILES)
        self.assertEqual({k: got[k] for k in old}, old)
        self.assertEqual(got["engine"]["readiness"], "VPCS> ?$")

    def test_every_type_on_the_master_says_the_agents_builder(self):
        """EVE removal, Part 8: no other builder; an `auto` type with no gate record is the agent's too."""
        for node, tid, kind, builder in ((VIOS, "viosl2", "switch", "twinax"),
                                         ({"name": "R", "type": "iol", "template": "iol", "image": "L2.bin", "ethernet": "1"}, "iol", "router", "twinax"),
                                         ({"name": "C", "type": "docker", "template": "docker", "image": "alpine:3.20", "ethernet": "1"}, "docker", "host", "twinax")):
            got, _ = self.res(node)
            self.assertEqual((got["engine"]["type"], got["engine"]["kind"], got["engine"]["builder"], got["engine"]["machine"]), (tid, kind, builder, "master"))
            self.assertEqual((got["node"], got["console_port"], got["type"]), (2, 32898, node["type"]))
            self.assertNotIn("qemu", got)                               # no machine's options asked for "master" itself

    def test_an_eve_only_type_on_a_member_keeps_todays_refusal(self):
        with self.assertRaises(clusterspec.SpecError) as e:
            self.res({"name": "R", "type": "lxc", "template": "lxc", "image": "x", "ethernet": "1"}, "m1")
        self.assertIn("master only", str(e.exception))
        with self.assertRaises(clusterspec.SpecError) as e:                     # Dynamips has a twinax builder now (lane L6a): the same
            self.res({"name": "R", "type": "dynamips", "template": "c7200", "image": "c7200.image", "ethernet": "1"}, "m1")
        self.assertIn("is not on the master", str(e.exception))
        with self.assertRaises(clusterspec.SpecError) as e:                     # IOL has a twinax builder now: what stops it is said
            self.res({"name": "R", "type": "iol", "template": "iol", "image": "L2.bin", "ethernet": "1"}, "m1")
        self.assertIn("is not on the master", str(e.exception))

    def test_a_ceos_device_gets_its_types_start_command_environment_and_init(self):
        """cEOS-lab imported from a tar file has no command of its own: the shipped ceos type gives containerlab's
        (/sbin/init with its settings) and environment, ahead of the image's; a plain container keeps its image's."""
        img = {"key": "ceos_4", "files": [{"file": "rootfs.tar", "size": 5}], "cmd": ["/bin/sh"], "env": ["PATH=/x"], "cwd": "/"}
        files = lambda kind, image: dict(img) if kind == "ctr" else []
        res = lambda tpl: devtypes.resolve(self.s, LAB, {"nodes": {2: {"name": "r2", "type": "docker", "template": tpl, "image": "ceos:4.34.1F",
                                                                       "ethernet": "3", "interfaces": {}}}, "networks": {}},
                                           2, 1, {}, 32898, {"2": "m1"}, lambda m: "10.0.0.2", files)["ctr"]
        c = res("ceos")
        self.assertEqual(c["cmd"][0], "/sbin/init")
        self.assertIn("systemd.setenv=ETBA=1", c["cmd"])
        self.assertEqual((c["env"][0], c["env"][-1], c["init"]), ("CEOS=1", "PATH=/x", True))
        self.assertEqual(res("docker"), img)                                   # no type block: the image's own, untouched
        # a type block that is not what it should be changes nothing it cannot carry
        self.assertEqual(devtypes.container_of({"container": {"cmd": "/sbin/init", "env": ["no equals", 3], "init": "yes"}}, img), img)
        # the image runs no login on its console: the type puts EOS's command line there (a unit, turned on), not editable;
        # the startup-config stays the lab's own, editable
        import day0files
        d0 = {f["name"]: f for f in day0files.declared(self.s.get("ceos"))}
        self.assertEqual((d0["startup-config"]["path"], d0["startup-config"]["lab_config"], d0["startup-config"]["editable"]),
                         ("/mnt/flash/startup-config", True, True))
        unit, on = d0["console.service"], d0["console.service.on"]
        self.assertEqual((unit["path"], unit["editable"], on["path"], on["editable"]),
                         ("/etc/systemd/system/twinax-console.service", False,
                          "/etc/systemd/system/multi-user.target.d/twinax-console.conf", False))
        self.assertIn("Wants=twinax-console.service", on["template"])     # a drop-in: a plain file turns it on (a .wants
        self.assertNotIn("TTYVHangup", unit["template"])                    # entry must be a link); no hangup of the console:
        # the recorder holds the terminal's other side (twinax-console pty_of), a vhangup would cut that too
        for line in ("TTYPath=/dev/console", "StandardInput=tty", "Restart=always", "exec Cli -p 15", "StartLimitIntervalSec=0"):
            self.assertIn(line, unit["template"])
        self.assertEqual(day0files.render(unit["template"], {"hostname": "r2"}), unit["template"])   # nothing in it is filled

    def test_a_node_whose_template_has_no_type_file_still_resolves(self):
        got, _ = self.res({**VIOS, "template": "custom-thing"}, "m1")
        self.assertEqual((got["engine"]["type"], got["engine"]["builder"], got["engine"]["readiness"]), ("custom-thing", "twinax", None))
        self.assertEqual(got["engine"]["interfaces"], ["eth0", "eth1", "eth2", "eth3"])

    def test_missing_node(self):
        with self.assertRaises(clusterspec.SpecError):
            devtypes.resolve(self.s, LAB, {"nodes": {}}, 9, 1, {}, 1, {}, lambda m: None, FILES)

    def test_a_type_with_no_template(self):
        t = self.s.get("twinax-host")
        self.assertIsNone(self.s.layers("twinax-host")["generated"])
        self.assertEqual((devtypes.builder_for(t, "master"), devtypes.builder_for(t, "m1"), (t.get("readiness") or {}).get("pattern")), ("twinax", "twinax", None))
        self.assertEqual(devtypes.builder_for({**t, "builder": "eve"}, "master", "eve"), "twinax")     # EVE removal: no other builder

    def test_image_record_is_made_once(self):
        calls = []
        def files(kind, image):
            calls.append(image)
            return [("virtioa.qcow2", 5)]
        r = devtypes.image_record(self.s, "viosl2", "viosl2-15.2", files)
        self.assertEqual(r, {"image": "viosl2-15.2", "files": [{"file": "virtioa.qcow2", "size": 5}], "version": "15.2", "pin": None, "gates": []})
        self.assertEqual(devtypes.image_record(self.s, "viosl2", "viosl2-15.2", files), r)
        self.assertEqual(calls, ["viosl2-15.2"])
        self.assertIsNone(devtypes.image_record(self.s, "viosl2", "", files))
        self.assertEqual(devtypes.image_record(self.s, "docker", "alpine:3.20", files, "docker")["version"], "3.20")


    def test_a_types_way_of_limiting_reaches_the_launch_spec_only_when_it_is_one_the_builder_knows(self):
        base, _ = self.res(VIOS, "m1")
        self.assertNotIn("memory", base["engine"])
        self.assertNotIn("cpu_share", base["engine"])
        self.s.set_local("viosl2", "limits.memory", "high")
        self.s.set_local("viosl2", "limits.cpu_share", "sideways")                  # not a way the builder knows: ignored
        got, _ = self.res(VIOS, "m1")
        self.assertEqual((got["engine"].get("memory"), got["engine"].get("cpu_share")), ("high", None))

    def test_the_builder_gate_record_decides_auto_on_the_masters_machine(self):
        """Engine spec 15 / plan 5a T8: each builder's gate run goes into the image record; `auto` follows the last counting
        run of each (at least 7 runs, median, p99 and worst), twinax's builder only when not worse on any axis beyond the
        larger of 5 % and the noise (review item 11: one median decided it). Rollback: `eve`."""
        files = lambda kind, image: [("virtioa.qcow2", 5)]
        t = self.s.get("viosl2")
        rec = lambda: devtypes.read_image_record(self.s, "viosl2", "viosl2-15.2")
        add = lambda b, med, p99, worst, runs=7, noise=0.2: devtypes.add_gate(self.s, "viosl2", "viosl2-15.2",
                                                                              {"builder": b, "median": med, "p99": p99, "worst": worst, "runs": runs, "noise": noise, "machine": "m"}, files)
        self.assertIsNone(rec())                                                     # read never makes one
        self.assertIsNone(devtypes.gate_verdict(rec()))
        add("eve", 13.6, 14.1, 14.5)
        self.assertEqual(rec()["files"], [{"file": "virtioa.qcow2", "size": 5}])        # the record it made lists the files as a start would
        self.assertIsNone(devtypes.gate_verdict(rec()))                              # one builder only: nothing decided
        add("twinax", 12.0, 12.5, 12.9, runs=5)
        self.assertIsNone(devtypes.gate_verdict(rec()))                              # 5 runs do not count
        add("twinax", 14.2, 14.5, 14.9)
        self.assertEqual(devtypes.gate_verdict(rec()), "twinax")                       # every axis within 5 %
        add("twinax", 13.0, 13.4, 16.0)
        self.assertEqual(devtypes.gate_verdict(rec()), "eve")                        # a better median, a worse worst case: EVE's
        self.assertEqual(devtypes.builder_for(t, "master", "eve"), "twinax")           # a record only: twinax's builder runs it (Part 8)
        for bad in ({"builder": "x", "median": 1, "p99": 1, "worst": 1}, {"builder": "eve", "median": 1}, {"builder": "eve", "median": "fast", "p99": 1, "worst": 1},
                    {"builder": "eve", "median": 3, "p99": 2, "worst": 4}):
            with self.assertRaises(ValueError):
                devtypes.add_gate(self.s, "viosl2", "viosl2-15.2", bad, files)
        self.assertIsNone(devtypes.add_gate(self.s, "viosl2", "", {"builder": "eve", "median": 1, "p99": 1, "worst": 1}, files))
        for i in range(30):
            add("eve", 10 + i, 10 + i, 10 + i)
        self.assertEqual(len(rec()["gates"]), devtypes.GATE_KEEP)

class SwitchPorts(unittest.TestCase):
    def test_a_built_in_switch_is_counted_by_its_builders_one_rule(self):
        """Full review 12-06, C18: devtypes counted every switch by `ethernet` (a Frame Relay switch's `serial` ports
        ignored, no 64-port limit) while its builder (l6f_switches.port_count) counted otherwise; each refresh of a
        running FR/ATM switch then gave it an Ethernet port its spec never had."""
        import l6f_switches
        nodes = {1: {"id": 1, "type": "frswitch", "serial": "6", "ethernet": "0"},
                 2: {"id": 2, "type": "ethswitch", "ethernet": "80"},
                 3: {"id": 3, "type": "ethhub", "ethernet": "12"},
                 4: {"id": 4, "type": "atmswitch", "serial": "3", "ethernet": "2"}}
        for n in nodes.values():
            self.assertEqual(devtypes.port_count(None, n), l6f_switches.port_count(n), n["type"])
        counted = devtypes.counted_view(None, {"nodes": nodes, "networks": {}})["nodes"]
        self.assertEqual([counted[i]["ethernet"] for i in (1, 2, 3, 4)], ["0", "8", "12", "0"])
        for i in (1, 4):                                            # no Ethernet port on a serial switch's refresh
            self.assertEqual(clusterspec.ports_of("L", {"nodes": counted, "networks": {}}, i, 0, {}, lambda *a: None), [])


class Readiness(unittest.TestCase):
    def test_a_line_is_given_only_on_the_builders_where_it_can_be_seen(self):
        """Review of 5c, item 7: a VPCS that EVE's builder starts prints its prompt before anyone can be connected; there it
        has no line (readiness unknown), never "pending" for ever."""
        t = {"readiness": {"pattern": "VPCS> ?$", "builders": ["twinax"]}}
        self.assertEqual((devtypes.readiness_pattern(t, "twinax"), devtypes.readiness_pattern(t, "eve")), ("VPCS> ?$", None))
        self.assertEqual(devtypes.readiness_pattern({"readiness": {"pattern": "x"}}, "eve"), "x")
        import json
        with open(os.path.join(os.path.dirname(__file__), "..", "..", "devtypes", "vpcs.json")) as f:
            self.assertIsNone(devtypes.readiness_pattern(json.load(f), "eve"))


class IosBootTime(unittest.TestCase):
    def test_every_shipped_ios_type_says_when_it_is_ready(self):
        """Codex r2 N-01: vIOS had no readiness line, so its boot time was never measured (the old service's prompt probe
        measured it). Every shipped IOS type ends its boot on the same banner, or, with no saved config, at its setup
        question (re-audit 12-14, D-N6: it stayed "pending" for ever there)."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(devtypes.__file__)), "agent"))
        import ready
        d = os.path.join(os.path.dirname(os.path.abspath(devtypes.__file__)), "devtypes")
        ios = {n: json.load(open(os.path.join(d, n))) for n in os.listdir(d) if n.endswith(".json")}
        ios = {n: t for n, t in ios.items() if (t.get("login") or {}).get("family") == "ios"}
        self.assertIn("vios.json", ios)
        for n, t in ios.items():
            for said in (b"\r\nPress RETURN to get started!\r\n", b"Would you like to enter the initial configuration dialog? [yes/no]: "):
                self.assertTrue(ready.Matcher((t.get("readiness") or {}).get("pattern")).feed(said), (n, said))
            self.assertFalse(ready.Matcher(t["readiness"]["pattern"]).feed(b"--- System Configuration Dialog ---\r\n"), n)

if __name__ == "__main__":
    unittest.main()

"""cfgrunner.py wired into the rest of twinax (lane L6c's patch): the lab store's `set_config` edit through the live
engine, the agent's config disks of device families (a named disk, the first boot only, an ISO written on the machine,
a Catalyst 9000V's profile at every start, a VPCS's start file, a container's network lines), the launch spec, the
agents that are told and the ones that are refused, and the EVE-compatible API's export."""
import base64, json, os, re, shutil, sys, tempfile, types, unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import test_cluster_wiring as W                                # the cluster test harness (it loads live with a stand-in core)
from test_launcher import Base as LauncherBase, LAB, vios, vpcs
from test_ctr import box
from test_cfgrunner import read_iso, read_fat, CONFIG, FakeLab, lab_tree
import caps, cfgdisk, cfgrunner, clusterspec, ctr, engine, labstore, launcher, unl

live = W.live
LAB_ID = "11111111-2222-3333-4444-555555555555"
UNL = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="t" id="{LAB_ID}" version="1">
  <topology>
    <nodes>
      <node id="1" name="R1" type="qemu" template="vios" image="vios-15.9" config="0" left="10" top="10"/>
      <node id="2" name="R2" type="qemu" template="veos" image="veos-4.28" config="0" left="50" top="10"/>
    </nodes>
  </topology>
</lab>
'''


class LabStoreEdit(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="twx-cfgw-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.path = os.path.join(self.d, "t.yaml")
        with open(self.path, "w") as f:
            f.write(UNL)
        self.addCleanup(engine.forget_all)

    def test_a_saved_config_goes_through_the_live_engine_into_the_lab_file(self):
        lab = engine.get(self.path)
        ev = lab.apply({"op": "set_config", "node": 1, "config": "hostname R1\n", "boot_from_saved": True}, "amal")
        # audit 12-08, M71: the event (kept in the lab's history, sent to every open page) says a config changed and how
        # large it is, never its text (the passwords inside it); the text is read through the config route
        self.assertEqual(ev["op"], {"op": "set_config", "node": 1, "config_size": 12, "boot_from_saved": True})
        self.assertEqual(ev["prev"], {"config": None, "boot_from_saved": False})
        ev2 = lab.apply({"op": "set_config", "node": 1, "config": "hostname R1 enable secret S3cr3t\n"}, "amal")
        self.assertEqual(ev2["prev"], {"config_size": 12})
        self.assertNotIn("S3cr3t", repr(list(lab.history)))
        lab.apply({"op": "set_config", "node": 1, "config": "hostname R1\n"}, "amal")
        lab.flush()
        tree = labstore.tree(self.path)
        self.assertEqual(unl.startup_config(tree, 1), "hostname R1\n")
        self.assertEqual(unl.view(tree)["nodes"][1]["config"], "1")
        self.assertIsNone(unl.startup_config(tree, 2))
        lab.apply({"op": "set_config", "node": 1, **ev["prev"]}, "amal")               # the undo
        self.assertIsNone(unl.startup_config(lab.tree, 1))
        self.assertEqual(unl.view(lab.tree)["nodes"][1]["config"], "0")

    def test_a_refused_edit_is_an_op_error_and_leaves_the_lab_as_it_was(self):
        lab = engine.get(self.path)
        before = unl.dump(lab.tree)
        for bad in ({"node": 9, "config": "x"}, {"node": 1, "config": 3}, {"node": 1}, {"node": 1, "boot_from_saved": "1"}, {}):
            with self.assertRaises(unl.OpError) as e:
                lab.apply({"op": "set_config", **bad}, "amal")
            self.assertEqual(e.exception.code, 400)
        self.assertEqual(unl.dump(lab.tree), before)
        self.assertEqual(lab.version, 0)

    def test_the_lab_store_takes_the_same_edit_and_keeps_it_in_its_own_format(self):
        lab = labstore.read(self.path)                                                   # contract C1: Lab.apply
        prev = {}
        self.assertEqual(lab.apply({"op": "set_config", "node": 2, "config": "hostname sw\n! é\n", "boot_from_saved": True}, prev),
                         unl.apply(unl.load(UNL), {"op": "set_config", "node": 2, "config": "hostname sw\n! é\n", "boot_from_saved": True}))
        self.assertEqual(prev, {"config": None, "boot_from_saved": False})
        out = os.path.join(self.d, "t.yaml")
        labstore.write(lab, out)
        again = labstore.read(out)
        self.assertEqual(again.startup_config(2), "hostname sw\n! é\n")
        self.assertEqual(again.view()["nodes"][2]["config"], "1")
        before = again.to_yaml()
        for bad in ({"node": 9, "config": "x"}, {"node": 2, "config": 3}, {"node": 2}, {"node": 2, "boot_from_saved": 1}):
            prev = {}
            with self.assertRaises(unl.OpError):                                         # the same refusals as unl's, and nothing changed
                again.apply({"op": "set_config", **bad}, prev)
            self.assertEqual((again.to_yaml(), prev), (before, {}), bad)

    def test_an_export_keeps_each_devices_config_through_the_engine_and_is_in_the_file_when_it_answers(self):
        from test_cfgrunner import Clock, Doors, device_for, EXPORT, IOS_RUN
        clock = Clock()
        lab = engine.get(self.path)
        doors = Doors(clock=clock, lab=lab, devices={1: device_for(EXPORT["vios"], clock)[0]}, up={1})
        out = cfgrunner.Runner(doors, sleep=lambda s: None, clock=clock).export("/t.yaml", None, 0, "amal")
        self.assertEqual([(r["node"], r["result"]) for r in out["results"]], [(1, "exported"), (2, "not_running")])
        self.assertEqual(unl.startup_config(labstore.tree(self.path), 1), IOS_RUN)       # no wait: the answer came after the save


def family(template, node=2, on=True, text=CONFIG, **kw):
    """A vIOS-shaped launch entry carrying the delivery of `template`'s family."""
    return vios(day0=cfgrunner.delivery(template, LAB, node, text, on), **kw)


class AgentConfigDisks(LauncherBase):
    def argv(self, node=2):
        return self.host.units[f"twinax-9858adcd-{node}"]["argv"]

    def test_a_cdrom_family_gets_an_iso_written_here_at_its_first_boot_only(self):
        L = self.launcher()
        with patch.object(cfgdisk, "_iso_tool", lambda which=None: (_ for _ in ()).throw(AssertionError("no tool is asked"))):
            L.reconcile([family("csr1000v")])
        disk = os.path.join(self.wd(), "day0.img")
        argv = self.argv()
        self.assertIn(f"file={disk},if=none,id=twinaxday0,format=raw,readonly=on,media=cdrom", argv)
        self.assertIn("ide-cd,drive=twinaxday0", argv)
        with open(disk, "rb") as f:
            self.assertEqual(read_iso(f.read())[0], {"iosxe_config.txt": CONFIG.encode()})
        L.reconcile([])
        L.reconcile([family("csr1000v", text="hostname other\n")])                       # a later start: its own NVRAM has it
        self.assertFalse(any("twinaxday0" in a for a in self.argv()))
        d = next(r["day0"] for r in L.report() if r["node"] == 2)
        self.assertEqual(d["result"], "skipped")

    def test_a_junos_disk_its_steps_mount_as_vtbd_is_a_virtio_disk(self):
        L = self.launcher()
        L.reconcile([family("vsrx")])
        argv = self.argv()
        i = argv.index(f"file={os.path.join(self.wd(), 'day0.img')},if=none,id=twinaxday0,format=raw,readonly=on")
        self.assertEqual(argv[i + 2], "virtio-blk-pci,drive=twinaxday0")

    def test_a_disk_the_run_options_name_is_written_under_that_name_with_its_options_at_the_first_boot(self):
        L = self.launcher()
        L.reconcile([family("c8000v")])
        iso = os.path.join(self.wd(), "config.iso")
        with open(iso, "rb") as f:
            self.assertEqual(read_iso(f.read())[0], {"iosxe_config.txt": CONFIG.encode()})
        argv = self.argv()
        self.assertEqual(argv[argv.index("-cdrom") + 1], "config.iso")
        self.assertFalse(any("twinaxday0" in a for a in argv))                             # never attached a second time by the launcher
        self.assertFalse(os.path.exists(os.path.join(self.wd(), "day0.img")))
        L.reconcile([])
        L.reconcile([family("c8000v")])
        self.assertNotIn("-cdrom", self.argv())                                          # the first boot only

    def test_a_start_that_never_got_going_gives_the_named_disk_and_its_options_again(self):
        L = self.launcher()
        L.reconcile([family("c8000v")])
        done = os.path.join(self.wd(), launcher.DAY0_DONE)
        with open(done) as f:
            rec = json.load(f)
        self.assertEqual((rec["disk"], rec["image"], rec["boots"], rec["options"]), (["config.iso", "iso", "ide"], True, "first", "-cdrom config.iso"))
        L.reconcile([])
        with open(done, "w") as f:
            json.dump({**rec, "booted": False}, f)                                       # its files were in; it never booted
        L.reconcile([family("c8000v")])
        self.assertEqual(self.argv()[self.argv().index("-cdrom") + 1], "config.iso")

    def test_a_vpcs_whose_first_start_failed_after_its_start_file_was_written_starts_again(self):
        fail = [True]
        real = self.host.run
        self.host.run = lambda cmd: (1, "boom") if fail[0] and cmd[0] == "systemd-run" else real(cmd)
        L = self.launcher()
        pc = lambda text: {**vpcs(), "day0": cfgrunner.delivery("vpcs", LAB, 1, text, True)}
        L.reconcile([pc("set pcname A\n")])
        self.assertEqual(self.states(L)[(LAB, 1)][0], "failed")
        start = os.path.join(self.wd(1), "startup.vpc")
        with open(os.path.join(self.wd(1), launcher.DAY0_PENDING)) as f:
            self.assertIn("startup.vpc", json.load(f)["own"])                            # this launcher's own file, recorded
        fail[0] = False
        L.reconcile([])
        L.reconcile([pc("set pcname B\n")])                                             # edited in between: its first boot again
        self.assertEqual(self.states(L)[(LAB, 1)][0], "starting")
        with open(start) as f:
            self.assertEqual(f.read(), "set pcname B\n")
        L.reconcile([])
        os.remove(os.path.join(self.wd(1), launcher.DAY0_DONE))                          # a failed first start again, and this
        with open(os.path.join(self.wd(1), launcher.DAY0_PENDING), "w") as f:            # time the file is not the one it wrote
            json.dump({"own": {"startup.vpc": "0" * 64}}, f)
        L.reconcile([pc("set pcname C\n")])
        state, why = self.states(L)[(LAB, 1)]
        self.assertEqual(state, "failed")
        self.assertIn("already has a file of that name", why)
        with open(start) as f:
            self.assertEqual(f.read(), "set pcname B\n")                                # never written over

    def test_a_catalyst_9000v_has_its_profile_on_its_disk_at_every_start_and_its_config_only_at_the_first(self):
        L = self.launcher()
        nine = lambda **k: family("cat9kv", qemu={**vios()["qemu"], "options": "-machine type=pc,accel=kvm -cdrom config.iso"}, **k)
        L.reconcile([nine()])
        iso = os.path.join(self.wd(), "config.iso")
        with open(iso, "rb") as f:
            first = read_iso(f.read())
        self.assertEqual(sorted(first[0]), ["conf/vswitch.xml", "iosxe_config.txt", "vswitch.xml"])
        self.assertEqual(first[1], ["conf"])
        self.assertEqual(self.argv().count("-cdrom"), 1)                                 # its own run options name it: nothing added
        L.reconcile([])
        L.reconcile([nine()])
        with open(iso, "rb") as f:
            later = read_iso(f.read())
        self.assertEqual(sorted(later[0]), ["conf/vswitch.xml", "vswitch.xml"])          # the config was its first boot's
        self.assertEqual(later[0]["conf/vswitch.xml"], first[0]["conf/vswitch.xml"])     # the same serial number
        os.remove(iso)                                                                   # a device that came without it (moved in)
        L.reconcile([])
        L.reconcile([nine(on=False)])
        self.assertTrue(os.path.exists(iso))

    def test_a_vjunos_stick_keeps_its_small_letter_label_and_comes_with_its_usb_options(self):
        L = self.launcher()
        L.reconcile([family("vjunosrouter")])
        with open(os.path.join(self.wd(), "virtiob.qcow2"), "rb") as f:
            files, label = read_fat(f.read())
        self.assertEqual((sorted(files), label), (["vmm-config.tgz"], "vmm-data"))
        stick = next(dict(launcher._kv(x)) for x in self.argv() if "id=stick" in x)
        self.assertEqual(stick, {"if": "none", "id": "stick", "format": "raw", "file": "virtiob.qcow2", "snapshot": "on"})   # read, never written
        self.assertIn("usb-storage,bus=xhci.0,drive=stick", " ".join(self.argv()))

    def test_a_disk_named_like_one_of_the_devices_own_disks_is_refused(self):
        L = self.launcher()
        d = cfgrunner.delivery("c8000v", LAB, 2, CONFIG, True)
        d["disk"]["image"] = "virtioa.qcow2"
        L.reconcile([vios(day0=d)])
        state, why = self.states(L)[(LAB, 2)]
        self.assertEqual(state, "failed")
        self.assertIn("cannot be named", why)
        for bad in ("../x.iso", ".day0-done", "a/b.iso"):
            d["disk"]["image"] = bad
            with self.assertRaises(launcher.LaunchError):
                launcher._disk_image(d["disk"], vios())

    def test_a_vpcs_gets_its_start_file_in_its_own_folder_at_its_first_boot_only(self):
        L = self.launcher()
        pc = {**vpcs(), "day0": cfgrunner.delivery("vpcs", LAB, 1, "set pcname PC1\nip 10.0.0.5/24\n", True)}
        L.reconcile([pc])
        start = os.path.join(self.wd(1), "startup.vpc")
        with open(start) as f:
            self.assertEqual(f.read(), "set pcname PC1\nip 10.0.0.5/24\n")
        with open(start, "w") as f:
            f.write("set pcname MINE\n")                                                 # the device's own `save`
        L.reconcile([])
        L.reconcile([{**pc, "day0": cfgrunner.delivery("vpcs", LAB, 1, "set pcname LAB\n", True)}])
        with open(start) as f:
            self.assertEqual(f.read(), "set pcname MINE\n")                              # never written over
        for bad in ("../startup.vpc", ".day0-done", "virtioa.qcow2", "nvram_00001", "a/b.vpc"):
            self.assertIsNone(launcher.OWN_FILE_OK.match(bad), bad)

    def test_a_containers_network_lines_run_in_its_own_namespace_at_every_start_and_a_bad_one_is_said(self):
        text = "ip addr add 10.0.0.2/24 dev eth0\nip netns exec x sh\nip route add default via 10.0.0.1\n"
        self.assertIsNone(launcher.netns_line_ok("ip netns exec x sh"))
        self.assertIsNone(launcher.netns_line_ok("ip link set eth0 netns 1"))
        self.assertIsNone(launcher.netns_line_ok("ip -batch /etc/shadow"))
        self.assertIsNone(launcher.netns_line_ok("ip link set dev eth0 xdp obj /tmp/p.o"))
        self.assertEqual(launcher.netns_line_ok("ip -4 a add 10.0.0.2/24 dev eth0"), ["ip", "-4", "address", "add", "local", "10.0.0.2/24", "dev", "eth0"])
        ran = []
        L = types.SimpleNamespace(run=lambda cmd: (ran.append(cmd), (0, ""))[1], day0={},
                                  _crun_state=lambda root, name: None)     # no runtime state: the pid record is skipped
        k = (LAB, 3)
        d0 = {"netns": [l for l in text.splitlines()]}                                    # as an older master might send them
        launcher.Launcher._netns_lines(L, k, d0)
        L.day0[k] = {"result": "skipped", "boot": 7.0, "reason": "it booted before with its own disk"}      # a later start's note for its files
        launcher.Launcher._netns_said(L, k, d0)
        name = ctr.name_of(*k)
        self.assertEqual(ran, [["ip", "netns", "exec", name, "ip", "address", "add", "local", "10.0.0.2/24", "dev", "eth0"],
                               ["ip", "netns", "exec", name, "ip", "route", "add", "to", "default", "via", "10.0.0.1"]])
        self.assertEqual(L.day0[k]["result"], "applied")
        self.assertIn("ip netns exec x sh (not a line twinax runs)", L.day0[k]["reason"])
        self.assertEqual((L.day0[k]["files"], L.day0[k]["boot"]), (["network"], 7.0))
        # as this master sends them: the refused line is not in the text that runs, only named beside it, and still said
        dl = cfgrunner.delivery("docker", LAB, 3, text, True)
        e = {"type": "docker", "day0": dl}
        self.assertNotIn("ip netns exec x sh", dl["files"][0]["text"])
        ran.clear()
        d0 = {"netns": launcher._netns_of(e), "netns_refused": launcher._netns_refused_of(e)}
        launcher.Launcher._netns_lines(L, k, d0)
        L.day0[k] = {}
        launcher.Launcher._netns_said(L, k, d0)
        self.assertEqual(len(ran), 2)
        self.assertIn("ip netns exec x sh (not a line twinax runs)", L.day0[k]["reason"])
        launcher.Launcher._netns_lines(L, k, {"netns": []})
        self.assertEqual(len(ran), 2)
        L.day0[k] = {"result": "failed", "reason": "its day-0 files could not be given"}
        launcher.Launcher._netns_said(L, k, d0)
        self.assertEqual(L.day0[k]["result"], "failed")                                  # what failed is what is said
        import inspect
        src = inspect.getsource(launcher.Launcher._launch)
        self.assertLess(src.index("self._netns_lines(k, d0)"), src.index("self._day0_done(k, wd, d0)"))
        self.assertLess(src.index("self._day0_done(k, wd, d0)"), src.index("self._netns_said(k, d0)"))

    def test_the_agent_and_the_master_hold_the_same_allow_list_for_network_lines(self):
        from test_cfgrunner import ADDED_LINES, COMBINED_LINES, DOCKER_LINES, REFUSED_LINES
        for line in DOCKER_LINES + ADDED_LINES + COMBINED_LINES + list(REFUSED_LINES.values()):
            self.assertEqual(launcher.netns_line_ok(line), cfgrunner.netns_words(line), line)
        self.assertEqual(launcher.NETNS_ALLOW, cfgrunner.NETNS_ALLOW)

    def test_this_agent_says_it_knows_them(self):
        self.assertGreaterEqual(caps.DAY0["config"], 1)
        self.assertEqual(caps.DAY0["ways"], ["disk", "file", "env"])


class LaunchSpec(unittest.TestCase):
    def ctl(self, day0_caps):
        m = {"id": "m1", "name": "node-a", "caps": {"kvm": True, **({"day0": day0_caps} if day0_caps is not None else {})}}
        return types.SimpleNamespace(CTL=types.SimpleNamespace(pool_members=lambda: [m]))

    def test_a_type_with_no_day0_file_of_its_own_gets_its_familys_delivery(self):
        tree = lab_tree({1: ("R1", "csr1000v", "qemu"), 2: ("PC", "linux", "qemu")}, {1: CONFIG})
        lab = types.SimpleNamespace(tree=tree)
        view = unl.view(tree)
        with patch.dict(sys.modules, {"devtypes": types.SimpleNamespace(type_of=lambda store, node: {"id": node.get("template")}),
                                      "enginetypes": types.SimpleNamespace(STORE=None)}):
            d = live.day0_delivery(lab, LAB_ID, view, 1, {"qemu_options": "-machine type=pc"})
            self.assertEqual(d, cfgrunner.delivery("csr1000v", LAB_ID, 1, CONFIG, True))
            self.assertEqual((d["config"], d["disk"]["format"]), (1, "iso9660"))
            self.assertIsNone(live.day0_delivery(lab, LAB_ID, view, 2))
            with patch.object(cfgrunner, "delivery", side_effect=cfgrunner.ConfigError("a content twinax does not know")):
                with self.assertRaises(clusterspec.SpecError) as e:
                    live.day0_delivery(lab, LAB_ID, view, 1)
            self.assertIn("R1: its saved config cannot be given to it", str(e.exception))

    def test_a_service_gets_its_network_lines_beside_its_own_files_and_an_frr_router_its_plan(self):
        """A DNS or RADIUS service names files of its own, so the addresses saved for it went nowhere (12-20)."""
        import day0files, devtypes, shutil, tempfile
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        types_ = devtypes.Store(os.path.join(tmp, "t"), shipped_dir=os.path.join(os.path.dirname(live.__file__), "devtypes"))
        lines = "#!/bin/sh\nhostname D\nip addr add 10.0.0.2/24 dev eth0\n"
        tree = lab_tree({1: ("D", "svc-dns", "docker"), 2: ("F", "frr", "docker"), 3: ("G", "frr", "docker"), 4: ("E", "svc-dns", "docker"), 5: ("H", "myhost", "docker")}, {1: lines, 5: lines})
        lab, view, st = types.SimpleNamespace(tree=tree), unl.view(tree), day0files.Store(os.path.join(tmp, "d"))
        st.plan(LAB_ID, {2: {"frr.conf": "hostname planned\n"}, 3: {"frr.conf": "hostname planned\n"}})
        st.put(LAB_ID, 3, types_.get("frr"), "frr.conf", "hostname mine\n")
        with patch.object(day0files, "store", lambda: st), patch.dict(sys.modules, {"enginetypes": types.SimpleNamespace(STORE=types_, devtypes=devtypes)}):
            got = {n: live.day0_delivery(lab, LAB_ID, view, n) for n in (1, 2, 3, 4, 5)}
            self.assertEqual([cfgrunner.ways(t)["apply"] for t in ("svc-dns", "ceos", "linux-host", "nosuch")], ["network lines", "start file", None, None])
        texts = {n: {f["name"]: f["text"] for f in d["files"]} for n, d in got.items()}
        self.assertEqual((texts[1]["network"], got[1]["config"]), ("ip addr add 10.0.0.2/24 dev eth0\n", 1))
        self.assertIn("domain=lab", texts[1]["dnsmasq.conf"])
        self.assertEqual((texts[2]["frr.conf"], texts[3]["frr.conf"]), ("hostname planned\n", "hostname mine\n"))
        self.assertNotIn("network", texts[4])
        self.assertEqual(texts[5]["network"], "ip addr add 10.0.0.2/24 dev eth0\n")         # an admin's own container type, no word of configs in it
        self.assertEqual(st.texts(LAB_ID, 2), {"frr.conf": "hostname planned\n"})         # it goes out with the lab

    def test_the_frr_console_survives_the_keys_of_its_users(self):
        """Ctrl-C reaches every program of a terminal: the loop, or FRR itself, ended with the user's ping (review 2, 1). The shipped command
        under a real terminal, with stand-ins for vtysh and docker-start."""
        import contextlib, json, pty, select, shutil, signal, tempfile, time
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        with open(os.path.join(os.path.dirname(live.__file__), "devtypes", "frr.json")) as f:
            box = json.load(f)["container"]
        self.assertTrue(box["init"])             # FRR's routing programs ask for SYS_ADMIN and stop without it (live, 12-20)
        cmd = box["cmd"][-1].replace("/usr/lib/frr/docker-start", tmp + "/docker-start").replace("/etc/frr", tmp).replace("sh -l", "sh")     # no login files of this machine
        def stub(name, text):
            with open(os.path.join(tmp, name), "w") as f:
                f.write("#!/bin/sh\n" + text)
            os.chmod(os.path.join(tmp, name), 0o755)
        with open(os.path.join(tmp, "daemons"), "w") as f:
            f.write("ospfd=yes\nbgpd=no\nvtysh_enable=yes\n")
        stub("docker-start", f"echo $$ > {tmp}/pid\nexec sleep 60\n")
        stub("vtysh", f'if [ "$1" = -d ]; then echo $2 >> {tmp}/asked; [ -e {tmp}/up ]; exit; fi\ntrap "" INT; echo PROMPT; while read l; do [ "$l" = exit ] && exit; echo "got $l"; done; exit 0\n')
        pid, fd = pty.fork()
        if not pid:
            os.environ["PATH"] = tmp + ":" + os.environ["PATH"]
            os.execvp("/bin/sh", ["/bin/sh", "-c", cmd])
        self.addCleanup(os.close, fd)
        def end():
            os.kill(pid, signal.SIGKILL); os.waitpid(pid, 0)
            if os.path.exists(tmp + "/pid"):
                with open(tmp + "/pid") as f, contextlib.suppress(ProcessLookupError):
                    os.kill(int(f.read()), signal.SIGKILL)
        self.addCleanup(end)
        seen = []
        def until(word, s=15):
            end = time.time() + s
            while time.time() < end:
                if select.select([fd], [], [], 0.2)[0]:
                    seen.append(os.read(fd, 4096).decode("utf-8", "replace"))
                if word in "".join(seen):
                    seen.clear()
                    return
            self.fail(f"no {word!r} in {seen}")
        time.sleep(1.5)
        os.write(fd, b"\x03\x1a\x03"); time.sleep(1.2)
        self.assertEqual(os.waitpid(pid, os.WNOHANG), (0, 0))                              # still waiting for its routing programs
        open(tmp + "/up", "w").close(); until("PROMPT")
        os.write(fd, b"\x03"); time.sleep(0.3); os.write(fd, b"hello\n"); until("got hello")
        os.write(fd, b"exit\n"); time.sleep(1); os.write(fd, b"exit\n"); until("PROMPT")    # to the shell, and back
        with open(tmp + "/pid") as f:
            frr = int(f.read())
        os.kill(frr, 0)                                                                     # FRR itself never heard a key
        self.assertNotEqual(os.getsid(frr), os.getsid(pid)); os.kill(frr, signal.SIGKILL)
        with open(tmp + "/asked") as f:
            self.assertEqual(set(f.read().split()), {"zebra", "ospfd"})

    def test_an_agent_that_does_not_know_config_disks_is_refused_with_a_sentence(self):
        spec = {"name": "R1", "day0": cfgrunner.delivery("csr1000v", LAB_ID, 1, CONFIG, True)}
        with self.assertRaises(clusterspec.SpecError) as e:
            live.day0_check(spec, "m1", self.ctl({"ways": ["disk", "file", "env"], "disk": ["vfat", "iso"]}))      # agent 0.7.20
        self.assertIn("update that machine's agent", str(e.exception))
        live.day0_check(spec, "m1", self.ctl(dict(caps.DAY0)))
        box_ = {"name": "c1", "day0": cfgrunner.delivery("docker", LAB_ID, 3, "ip addr add 10.0.0.2/24 dev eth0\n", True)}
        live.day0_check(box_, "m1", self.ctl(dict(caps.DAY0)))
        with self.assertRaises(clusterspec.SpecError):
            live.day0_check(box_, "m1", self.ctl({"ways": ["disk", "file", "env"]}))
        vios = {"name": "R2", "day0": cfgrunner.delivery("vios", LAB_ID, 4, CONFIG, True)}      # its disk has a partition table
        self.assertEqual(vios["day0"]["disk"].get("table"), "mbr")
        with self.assertRaises(clusterspec.SpecError) as e:                                     # an agent before 12-07 writes none
            live.day0_check(vios, "m1", self.ctl({k: v for k, v in caps.DAY0.items() if k != "table"}))
        self.assertIn("update that machine's agent", str(e.exception))
        live.day0_check(vios, "m1", self.ctl(dict(caps.DAY0)))
        asa = {"name": "FW", "day0": cfgrunner.delivery("asav", LAB_ID, 5, CONFIG, True)}       # A9: its CD is read without Joliet
        self.assertEqual((asa["day0"]["disk"].get("names"), asa["day0"]["files"][0]["path"]), ("rock_ridge", "day0-config"))
        with self.assertRaises(clusterspec.SpecError) as e:                                     # an agent before 12-23 writes no Rock Ridge
            live.day0_check(asa, "m1", self.ctl({k: v for k, v in caps.DAY0.items() if k != "names"}))
        self.assertIn("update that machine's agent", str(e.exception))
        live.day0_check(asa, "m1", self.ctl(dict(caps.DAY0)))
        fgt = {"name": "FGT", "day0": cfgrunner.delivery("fortinet", LAB_ID, 6, CONFIG, True)}  # FortiOS reads Joliet: any agent of today
        self.assertEqual((fgt["day0"]["disk"]["label"], fgt["day0"]["files"][0]["path"]), ("config-2", "openstack/latest/user_data"))
        live.day0_check(fgt, "m1", self.ctl({k: v for k, v in caps.DAY0.items() if k != "names"}))
        typed = {"name": "sw", "day0": cfgrunner.delivery("veos", LAB_ID, 2, CONFIG, True)}     # a console family: any agent of today
        live.day0_check(typed, "m1", self.ctl({"ways": ["disk", "file", "env"]}))

    def test_a_first_boot_reported_by_a_machine_starts_what_the_family_still_needs(self):
        heard, events = [], []
        lab = types.SimpleNamespace(emit=lambda payload, by: events.append(payload))
        live._day0_said.clear()
        with patch.object(live.engine, "get", lambda path: lab), patch.object(live.core, "lab_paths", lambda ids: {LAB: "/x.yaml"}, create=True), \
                patch.object(live.core, "LABS", "/labs", create=True), patch.object(cfgrunner.RUNNER, "booted", lambda *a: heard.append(a)):
            for _ in range(3):
                live.day0_seen(LAB, 2, "sat1", {"result": "applied", "files": ["startup-config"], "boot": 5.0})
        self.assertEqual(heard, [(LAB, 2, "sat1", {"result": "applied", "files": ["startup-config"], "boot": 5.0})])   # once per start
        self.assertEqual(len(events), 1)


class CompatibleApi(unittest.TestCase):
    """PUT /api/labs/<lab>/nodes/export and /nodes/<id>/export answered by twinax's own exporter."""

    def setUp(self):
        import test_eveapi_api as A
        self.A = A
        self.case = A.Base("setUp")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.admin()
        self.case.lab("a")
        self.asked, self.results, self.locked = [], [], []
        runner = types.SimpleNamespace(export=lambda rel, nodes, tenant, by: (self.asked.append((rel, nodes, tenant, by)), {"results": self.results})[1])
        self.case.be.exporter = lambda: runner
        real = self.case.be.store.writing
        self.case.be.store.writing = lambda rel, wait=25: (self.locked.append(rel), real(rel, wait))[1]

    def test_the_whole_lab_and_one_node_with_the_old_answers(self):
        c = self.case
        st, d, _ = c.ask("PUT", "/api/labs/a.yaml/nodes/export", {})
        self.assertEqual((st, d["message"]), (200, "Nodes exported (80057)."))           # nothing runs: nothing to do
        self.assertEqual(self.asked, [])
        st, d, _ = c.ask("PUT", "/api/labs/a.yaml/nodes/1/export", {})
        self.assertEqual((st, d["message"]), (400, "Failed to export config (16)."))     # not running
        c.up.update({1, 2})
        self.results = [{"node": 1, "result": "exported"}, {"node": 2, "result": "no_method"}]
        st, d, _ = c.ask("PUT", "/api/labs/a.yaml/nodes/export", {})
        self.assertEqual((st, d["message"]), (200, "Nodes exported (80057)."))
        self.assertEqual(self.asked, [("/a.yaml", [1, 2], 0, "admin")])
        self.results = [{"node": 1, "result": "exported"}, {"node": 2, "result": "no_answer", "reason": "device did not answer"}]
        self.assertEqual(c.ask("PUT", "/api/labs/a.yaml/nodes/export", {})[1]["message"], "Failed to export config (16).")
        self.results = [{"node": 2, "result": "no_method"}]
        st, d, _ = c.ask("PUT", "/api/labs/a.yaml/nodes/2/export", {})
        self.assertEqual((st, d["message"]), (400, "Export not supported (19)."))
        self.results = [{"node": 1, "result": "exported"}]
        st, d, _ = c.ask("PUT", "/api/labs/a.yaml/nodes/1/export", {})
        self.assertEqual((st, d["message"]), (200, "Node exported (80058)."))
        self.assertEqual(self.asked[-1], ("/a.yaml", [1], 0, "admin"))
        self.assertEqual(self.locked, [])                                                # never under the lab's writer lock

    def test_configs_read_and_not_written_to_the_lab_are_a_failure(self):
        """Audit 12-08, M59: the lab's file could not be written (a full disk), the configs were in memory only, and the
        answer was "exported"."""
        c = self.case
        c.up.add(1)
        self.results = [{"node": 1, "result": "exported"}]
        runner = types.SimpleNamespace(export=lambda *a: {"results": self.results, "warning": "[Errno 28] No space left on device"})
        c.be.exporter = lambda: runner
        st, d, _ = c.ask("PUT", "/api/labs/a.yaml/nodes/export", {})
        self.assertEqual((st, d["message"]), (400, "Failed to export config (16)."))

    def test_without_the_engine_export_is_not_supported_and_an_error_is_a_failure(self):
        c = self.case
        c.up.add(1)
        del c.be.exporter                                                                # the backend's own: no engine in this process
        c.be._engine = lambda: None                      # whatever other tests left loaded (the full suite loads the engine)
        self.assertEqual(c.ask("PUT", "/api/labs/a.yaml/nodes/export", {})[1]["message"], "Export not supported (19).")
        c.be.exporter = lambda: types.SimpleNamespace(export=lambda *a: 1 / 0)
        self.assertEqual(c.ask("PUT", "/api/labs/a.yaml/nodes/export", {})[1]["message"], "Failed to export config (16).")
        self.assertEqual(c.ask("PUT", "/api/labs/nope.yaml/nodes/export", {})[0], 404)


class SavedConfigRequest(W.Cluster):
    """A device's saved config read from its own files by the machine that holds them: asked in the heartbeat's answer,
    answered by the agent's own POST, like a console read."""

    def ask(self, answer, wait=3):
        import threading
        got = {}
        t = threading.Thread(target=lambda: got.update(self.ctl.config_read("sat1", LAB, 2, wait=wait)))
        t.start()
        for _ in range(300):
            if self.ctl.console_wants.get("sat1"):
                break
            threading.Event().wait(0.01)
        asks = list(self.ctl.console_wants["sat1"].values())
        self.assertEqual({k: asks[0][k] for k in ("op", "lab", "node")}, {"op": "config", "lab": LAB, "node": 2})
        if answer is not None:
            self.assertEqual(self.ctl.console_answer("sat1", {"results": [{"id": asks[0]["id"], **answer}]})["taken"], 1)
        t.join(5)
        self.assertEqual(self.ctl.console_wants.get("sat1"), {})
        return got

    def test_the_master_gets_the_text_or_the_machines_own_sentence(self):
        text = "hostname R1\n! é\nend\n"
        self.assertEqual(self.ask({"ok": True, "op": "config", "data": base64.b64encode(text.encode()).decode()}), {"config": text})
        self.assertEqual(self.ask({"ok": False, "op": "config", "why": "this router has saved nothing yet (it has no NVRAM file): start it once"}),
                         {"missing": "this router has saved nothing yet (it has no NVRAM file): start it once"})
        old = self.ask({"ok": True, "boot": 1, "data": base64.b64encode(b"Router>enable").decode()})      # an agent that read it as a console read
        self.assertIn("update that machine's agent", old["missing"])
        self.assertNotIn("config", old)
        self.assertIn("cannot be read", self.ask({"ok": True, "op": "config", "data": "not base64 !"})["missing"])
        self.assertIn("did not answer in time", self.ask(None, wait=0.05)["missing"])
        self.state("sat1", "offline")
        self.assertIn("offline", self.ctl.config_read("sat1", LAB, 2, wait=0.05)["missing"])

    def test_the_agent_reads_a_routers_nvram_with_dynamips_own_tool_and_says_why_when_it_cannot(self):
        import test_agent as TA
        import dynrun, twinax_agent
        posts = []
        link = types.SimpleNamespace(post=lambda path, body: (posts.append((path, body)), {"ok": True})[1])
        root = tempfile.mkdtemp(prefix="twx-cfgw-")
        self.addCleanup(shutil.rmtree, root, True)
        a = twinax_agent.Agent(TA.agent_dir(), link=link, sleep=lambda s: None, probe=lambda: {}, resources=lambda: {},
                             launcher=types.SimpleNamespace(workdir=lambda lab, node: os.path.join(root, "labs", lab, str(int(node)))))
        wd = a.launcher.workdir(LAB, 5)
        asked = []

        def export(folder):
            asked.append(folder)
            return {"startup": b"hostname R5\nend\n", "private": b""}
        recorder = lambda req: self.fail("a saved config is not the recorder's")
        with patch.object(dynrun, "export_config", export):
            a.answer_console([{"id": "c1", "op": "config", "lab": LAB, "node": 5}], call=recorder)     # nothing of it here
            os.makedirs(wd)
            a.answer_console([{"id": "c2", "op": "config", "lab": LAB, "node": 5}], call=recorder)     # a folder, nothing saved
            with open(os.path.join(wd, "c3725_i5_rom"), "wb") as f:
                f.write(b"\0" * 64)
            a.answer_console([{"id": "c3", "op": "config", "lab": LAB, "node": 5}], call=recorder)
            a.answer_console([{"id": "c4", "op": "config", "lab": "../../etc", "node": 5}], call=recorder)
        with patch.object(dynrun, "export_config", lambda folder: (_ for _ in ()).throw(dynrun.DynError("no saved configuration was found in this router's NVRAM"))):
            a.answer_console([{"id": "c5", "op": "config", "lab": LAB, "node": 5}], call=recorder)
        rows = {b["results"][0]["id"]: b["results"][0] for p, b in posts}
        self.assertEqual({p for p, b in posts}, {"/console"})
        self.assertEqual((rows["c3"]["ok"], rows["c3"]["op"], base64.b64decode(rows["c3"]["data"])), (True, "config", b"hostname R5\nend\n"))
        self.assertEqual(asked, [wd])
        for rid, word in (("c1", "holds nothing of that device"), ("c2", "saved nothing in a file"), ("c4", "not a lab"), ("c5", "no saved configuration was found")):
            self.assertEqual((rows[rid]["ok"], rows[rid]["op"]), (False, "config"), rid)
            self.assertIn(word, rows[rid]["why"], rid)

    def test_a_stopped_iol_device_on_a_member_is_read_out_of_its_nvram_there(self):
        """Audit 12-08, M23: its config could not be exported ("not running") though its files were on the member. The
        agent sends its NVRAM as it is, the master reads the config out of it with the reader the server already has."""
        import test_agent as TA
        import cfgrunner, twinax_agent
        posts = []
        link = types.SimpleNamespace(post=lambda path, body: (posts.append((path, body)), {"ok": True})[1])
        root = tempfile.mkdtemp(prefix="twx-cfgw-")
        self.addCleanup(shutil.rmtree, root, True)
        a = twinax_agent.Agent(TA.agent_dir(), link=link, sleep=lambda s: None, probe=lambda: {}, resources=lambda: {},
                             launcher=types.SimpleNamespace(workdir=lambda lab, node: os.path.join(root, "labs", lab, str(int(node)))))
        wd = a.launcher.workdir(LAB, 7)
        os.makedirs(wd)
        with open(os.path.join(wd, "nvram_00007"), "wb") as f:
            f.write(cfgrunner.nvram_write("hostname R7\nend\n", size_kb=64))
        a.answer_console([{"id": "n1", "op": "config", "lab": LAB, "node": 7}], call=lambda req: self.fail("not the recorder's"))
        row = posts[0][1]["results"][0]
        self.assertEqual((row["ok"], row["info"]), (True, "nvram"))
        got = self.ask({k: v for k, v in row.items() if k != "id"})            # the master's side
        self.assertEqual(cfgrunner.nvram_read(got["nvram"]), "hostname R7\nend\n")

    def test_a_stopped_router_is_exported_from_its_nvram_and_a_running_one_from_its_console_first(self):
        from test_cfgrunner import Clock, Doors, Ios, EXPORT, IOS_RUN
        clock = Clock()
        lab = FakeLab(lab_tree({1: ("R1", "c3725", "dynamips"), 2: ("R2", "c7200", "dynamips"), 3: ("R3", "c1710", "dynamips")}))
        lab.apply = lambda op, by, check=None: {"op": unl.apply(lab.tree, op, {})}       # the lab store's own edit
        running = Ios(clock, running=IOS_RUN)
        running.mode = "priv"
        dead = Ios(clock)
        dead.closed = True
        doors = Doors(clock=clock, lab=lab, devices={1: running, 3: dead}, up={1, 3})
        held = {2: "hostname R2\nend\n", 3: "hostname R3\nend"}
        doors.machine_config = lambda lab_id, node: held[node] if node in held else (_ for _ in ()).throw(cfgrunner.NotRunning("the device is not running, and no machine holds what it saved"))
        out = cfgrunner.Runner(doors, sleep=lambda s: None, clock=clock).export("/t.yaml", None, 0, "amal")
        by = {r["node"]: r for r in out["results"]}
        self.assertEqual((by[1]["result"], by[1]["reason"]), ("exported", "exported"))                 # its running config
        self.assertEqual(unl.startup_config(lab.tree, 1), IOS_RUN)
        self.assertEqual((by[2]["result"], by[2]["reason"]), ("exported", "exported: what it last saved (write memory), it is not running"))
        self.assertEqual(unl.startup_config(lab.tree, 2), "hostname R2\nend\n")
        self.assertEqual(by[3]["result"], "exported")                                                  # its console is dead: what it saved
        self.assertIn("what it last saved (write memory); its console:", by[3]["reason"])
        del held[2], held[3]
        out = cfgrunner.Runner(doors, sleep=lambda s: None, clock=clock).export("/t.yaml", [2, 3], 0, "amal")
        self.assertEqual([(r["node"], r["result"]) for r in out["results"]], [(2, "not_running"), (3, "no_answer")])   # each its own reason

    def test_a_folder_left_here_by_a_device_now_on_a_member_is_not_read(self):
        """Second pass P-24: the exporter read the folder this server's agent kept of a device that was then moved or
        pinned to a member: an old config exported as current."""
        import tempfile, shutil
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        here = lambda lab_id, n: os.path.join(root, str(n))
        os.makedirs(here(LAB, 3)); os.makedirs(here(LAB, 4))
        snaps = types.SimpleNamespace(on_member=lambda lab_id, n: "m2" if n == 3 else None)
        with patch.object(live, "agent_dir", here, create=True), patch.dict(sys.modules, {"live": live, "snapshots": snaps}):
            d = cfgrunner.Service()
            self.assertIsNone(d.folder(LAB, 3))                     # on a member now: never this server's old folder
            self.assertEqual(d.folder(LAB, 4), here(LAB, 4))        # its files are here

    def test_the_services_own_door_asks_the_machine_that_holds_the_router(self):
        asked = []
        ctl = types.SimpleNamespace(holders=lambda lab, node: ["m7"] if node == 4 else [],
                                    config_read=lambda mid, lab, node: (asked.append((mid, lab, node)), {"config": "hostname R\nend"} if node != 6 else {"missing": "node-a is offline"})[1])
        cl = types.SimpleNamespace(CTL=ctl, member_of=lambda lab, node: "m2" if node in (3, 6) else None)
        with patch.object(live, "_cluster", lambda: cl), patch.dict(sys.modules, {"live": live}):
            d = cfgrunner.Service()
            self.assertEqual(d.machine_config(LAB, 3), "hostname R\nend\n")                           # where it runs
            self.assertEqual(d.machine_config(LAB, 4), "hostname R\nend\n")                           # stopped: the machine that keeps its files
            with self.assertRaises(cfgrunner.NotRunning):
                d.machine_config(LAB, 5)
            with self.assertRaises(cfgrunner.Unreachable) as e:
                d.machine_config(LAB, 6)
            self.assertIn("node-a is offline", str(e.exception))
            ctl.config_read = lambda mid, lab, node: {"nvram": cfgrunner.nvram_write("hostname I4\nend", size_kb=64)}
            self.assertEqual(d.machine_config(LAB, 4), "hostname I4\nend\n")                        # an IOL device's NVRAM (M23)
        self.assertEqual(asked, [("m2", LAB, 3), ("m7", LAB, 4), ("m2", LAB, 6)])
        # helper item 18: stopped and placed automatically: no placement, no holder; the stop's record names the machine
        ctl.desired = types.SimpleNamespace(kept_on=lambda lab, node: {"m3": 10.0, "m9": 20.0} if node == 5 else {})
        ctl.config_read = lambda mid, lab, node: (asked.append((mid, lab, node)), {"config": "hostname R5\nend"})[1]
        with patch.object(live, "_cluster", lambda: cl), patch.dict(sys.modules, {"live": live}):
            self.assertEqual(cfgrunner.Service().machine_config(LAB, 5), "hostname R5\nend\n")
        self.assertEqual(asked[-1], ("m9", LAB, 5))                                                  # the newest stop's machine
        with patch.object(live, "_cluster", lambda: None), patch.dict(sys.modules, {"live": live}):
            with self.assertRaises(cfgrunner.NotRunning):
                cfgrunner.Service().machine_config(LAB, 3)


class Settings(unittest.TestCase):
    def test_the_enable_secret_and_the_licence_are_kept_with_the_devices_login_and_read_back_by_the_runner(self):
        d = tempfile.mkdtemp(prefix="twx-cfgw-")
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(HERE, "..", "..", "auto.py"), encoding="utf-8") as f:
            src = f.read()
        body = src[src.index("def configs_autopush(c):"):src.index("def autopush_list(c):")]
        self.assertIn('("enable_secret", 100), ("licence", 20000)', body)
        def load(p):
            if not os.path.exists(p):
                return {}
            with open(p) as f:
                return json.load(f)

        def save(p, data, c=None, lab=None):
            with open(p, "w") as f:
                json.dump(data, f)
        ns = {"lab_file": lambda c: (os.path.join(d, f"{LAB_ID}.json"), "/t.yaml"), "lab_nodes": lambda lab: {"3": {}}, "Fail": Exception,
              "lock": __import__("threading").Lock(), "load": load, "save": save}
        exec(body, ns)
        c = types.SimpleNamespace(body={"node": 3, "enable": False, "user": "lab", "password": "pw", "enable_secret": "en", "licence": "L1\nL2"}, user={}, cookie="")
        self.assertEqual(ns["configs_autopush"](c), {"node": 3, "auto": False})
        fake_auto = types.SimpleNamespace(LABDIR=d, load=ns["load"])
        with patch.dict(sys.modules, {"auto": fake_auto}):
            self.assertEqual(cfgrunner.Service().settings(LAB_ID, 3), {"user": "lab", "password": "pw", "enable": "en", "licence": "L1\nL2"})
            self.assertEqual(cfgrunner.Service().settings(LAB_ID, 4), {"user": None, "password": None, "enable": None, "licence": None})
        c.body = {"node": 3, "enable": True, "enable_secret": None}
        ns["configs_autopush"](c)
        with patch.dict(sys.modules, {"auto": fake_auto}):
            self.assertIsNone(cfgrunner.Service().settings(LAB_ID, 3)["enable"])


class _Fail(Exception):                                    # core.Fail: a refusal with its code
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


class AutopushAtTheQuestion(unittest.TestCase):
    """Fault 27: a vIOS is `ready` at its setup question (D-N6), where the push is refused (409) and nothing is typed:
    the hook gave up for that boot. It now waits for the answer."""

    def hook(self, answers, **over):
        """auto.py's autopush_on_ready with its doors stood in: push_config says `answers` in turn (an exception is raised)."""
        now, pushed, calls = [0.0], [], []

        def push_config(tenant, node, lab, text, cred, **kw):
            calls.append(now[0])
            a = answers[min(len(calls), len(answers)) - 1]
            if isinstance(a, Exception):
                raise a
            pushed.append(text)
            return {"ok": True}
        ns = self.auto(now, push_config=push_config, **over)
        ns.update(calls=calls, pushed=pushed, said=[], core=types.SimpleNamespace(server_error=lambda e: "Something went wrong"))
        ns["say_push"] = lambda *a: ns["said"].append(a)
        return ns

    def auto(self, now=None, **over):
        """auto.py from `def push_wanted` to the hook's registration (names the code had before fault 27's fix too), and
        push_config, with the stand-ins put in after (a clock that sleeps by moving on)."""
        with open(os.path.join(HERE, "..", "..", "auto.py"), encoding="utf-8") as f:
            src = f.read()
        now = now or [0.0]
        ns = {}
        exec(src[src.index("def push_config("):src.index("def push_settings(")], ns)
        exec(src[src.index("def push_wanted("):src.index("ON_READY.append(autopush_on_ready)")], ns)
        ns.update({"time": types.SimpleNamespace(time=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s)), "Fail": _Fail,
                   "lock": __import__("threading").Lock(), "push_wanted": lambda *a: True, "load": lambda p: {}, "LABDIR": "",
                   "lab_paths": lambda: {"L": "/l.yaml"}, "saved_config": lambda *a: "hostname R1\n", "push_settings": lambda *a: {},
                   "lab_nodes": lambda lab: {"1": {"template": "fortinet"}}, "re": re, "now": now, "say_push": lambda *a: None, **over})
        return ns

    def test_a_question_met_after_the_config_was_typed_never_types_it_again(self):
        """Reader of fault 27: the push's last look (wake=True) met a `[confirm]` the config's own last line left: the
        refusal was waited on and the whole config typed again after each answer (181 times in 30 minutes)."""
        typed = []

        def console_io(tenant, node, send=None, wait=3.0, wake=True, **k):
            if send is not None:
                typed.append(send)
                return ""
            if typed:                                                 # after the config: a question on screen
                raise _Fail(409, "its console is waiting for an answer or holds a line not yet entered ('[confirm]'): "
                                 "finish that on its console first")
            return "R1#"
        ns = self.auto(core=types.SimpleNamespace(console_io=console_io), console_login=lambda *a, **k: True)
        with self.assertRaises(_Fail):
            ns["autopush_on_ready"](0, 1, "L")
        self.assertEqual(typed, ["hostname R1"])
        self.assertEqual(ns["now"][0], 0.0)                           # and nothing waited for

    def test_a_push_in_configuration_mode_says_what_was_refused(self):
        """Duet B-316: the runner's own steps, never a line at the prompt; nothing typed while a question waits."""
        sent, asked = [], [None]

        def console_io(tenant, node, send=None, wait=3.0, wake=True, **k):
            sent.append(send)
            if asked[0]:
                raise asked[0]
            return "R1>"
        push = unittest.mock.Mock(return_value={"result": "partial", "reason": "its saved config was typed; the device refused 1 of them (line 2)"})
        ns = self.auto(core=types.SimpleNamespace(console_io=console_io), lab_nodes=lambda lab: {"1": {"template": "vios"}})
        ns["said"], ns["say_push"] = [], lambda *a: ns["said"].append(a)
        with unittest.mock.patch.object(cfgrunner.RUNNER, "push", push):
            ns["autopush_on_ready"](0, 1, "L")
            self.assertEqual((sent, push.call_count, ns["said"]), ([None], 1, [("L", 1, push.return_value["reason"])]))
            asked[0] = _Fail(409, "its console is at something")
            with self.assertRaises(_Fail):
                ns["push_config"](0, 1, "/l", "x\n", {}, lab_id="L")
            self.assertEqual(push.call_count, 1)
            asked[0], push.return_value = None, {"result": "failed", "reason": "no login"}
            with self.assertRaisesRegex(_Fail, "no login"):
                ns["push_config"](0, 1, "/l", "x\n", {}, lab_id="L")
        ns["lab_nodes"] = lambda lab: {"1": {"template": "paloalto"}}
        with self.assertRaisesRegex(_Fail, "cannot be typed into its console"):
            ns["push_config"](0, 1, "/l", "x\n", {}, lab_id="L")

    def test_the_push_waits_for_the_question_to_be_answered(self):
        asked = _Fail(409, "its console is waiting for an answer or holds a line not yet entered ('[yes/no]:'): finish that on its console first")
        ns = self.hook([asked, asked, asked, None])
        ns["autopush_on_ready"](0, 1, "L")
        self.assertEqual((len(ns["calls"]), ns["pushed"]), (4, ["hostname R1\n"]))
        self.assertEqual(ns["calls"][1:], [10.0, 20.0, 30.0])
        self.assertEqual(ns["_waiting"], set())
        with open(os.path.join(HERE, "..", "..", "core.py"), encoding="utf-8") as f:       # the sentence is core's own
            core_src = f.read()
        self.assertIn(ns["ASKED"], core_src[core_src.index("def _not_into"):core_src.index("def _console_io")])

    def test_another_refusal_is_not_waited_for_and_a_question_not_answered_is_given_up(self):
        ns = self.hook([_Fail(409, "could not reach a command prompt on that node"), None])
        with self.assertRaises(_Fail):
            ns["autopush_on_ready"](0, 1, "L")
        self.assertEqual(len(ns["calls"]), 1)                       # a wrong login is never tried over and over
        self.assertEqual(ns["said"], [("L", 1, "could not reach a command prompt on that node")])      # and the open lab says it
        ns = self.hook([OSError("/secret/path")])
        with self.assertRaises(OSError):
            ns["autopush_on_ready"](0, 1, "L")
        self.assertEqual(ns["said"], [("L", 1, "Something went wrong")])
        ns = self.hook([_Fail(409, "its console is waiting for an answer")])
        with self.assertRaises(_Fail):
            ns["autopush_on_ready"](0, 1, "L")
        self.assertEqual((ns["pushed"], ns["_waiting"]), ([], set()))
        self.assertLessEqual(ns["now"][0], ns["ASKED_WAIT_S"] + ns["ASKED_EVERY_S"])
        self.assertLessEqual(len(ns["calls"]), ns["ASKED_WAIT_S"] // ns["ASKED_EVERY_S"] + 1)

    def test_a_switch_turned_off_meanwhile_and_a_second_hook_beside_the_first(self):
        asked = _Fail(409, "its console is waiting for an answer")
        left = [True]
        ns = self.hook([asked], push_wanted=lambda *a: left[0])
        real = ns["push_config"]
        ns["push_config"] = lambda *a, **kw: (left.__setitem__(0, len(ns["calls"]) < 2), real(*a, **kw))[1]
        ns["autopush_on_ready"](0, 1, "L")                            # the person turned the switch off while it waited
        self.assertEqual((ns["pushed"], ns["_waiting"]), ([], set()))
        ns = self.hook([asked, asked, None])
        inner = []
        real = ns["push_config"]

        def push(*a, **kw):
            if len(ns["calls"]) == 1 and not inner:                   # a second boot's hook arrives while the first waits
                inner.append(1)
                ns["autopush_on_ready"](0, 1, "L")
            return real(*a, **kw)
        ns["push_config"] = push
        ns["autopush_on_ready"](0, 1, "L")
        self.assertEqual(ns["pushed"], ["hostname R1\n"])             # pushed once, by the one that waited
        self.assertEqual(ns["_waiting"], set())


class TimeLimit(unittest.TestCase):
    def test_config_work_is_bounded_by_the_labs_own_script_timeout(self):
        import l6f_labmeta
        tree = lab_tree({1: ("R1", "vios", "qemu")})
        lab = types.SimpleNamespace(tree=tree)
        self.assertEqual(cfgrunner.Service().timeout(lab), float(l6f_labmeta.script_timeout(tree)))
        self.assertEqual(cfgrunner.Service().timeout(lab), 300.0)                        # a lab that sets none
        tree.getroot().set("scripttimeout", "900")
        self.assertEqual(cfgrunner.Service().timeout(lab), 900.0)
        tree.getroot().set("scripttimeout", "soon")
        self.assertEqual(cfgrunner.Service().timeout(lab), 300.0)


class Started(unittest.TestCase):
    def test_the_service_registers_the_routes_at_its_start(self):
        with open(os.path.join(HERE, "..", "..", "twinax.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("import cfgrunner\ncfgrunner.register(core)", src)


if __name__ == "__main__":
    unittest.main()

"""Brief L6g, the shared files (docs/briefs/eve-removal-L6g.patch): the launcher's firmware and driver disk, the device spec,
the master's image route for the driver disk and agent packages, the members' update offer, the agent's extra routes, the
caps, the upload of VirtualBox/VMware disks and appliances, the GNS3 reader's VM nodes and the capture ticket's way in."""
import shutil, json, os, shlex, sys, tempfile, threading, types, unittest
from unittest.mock import patch

os.environ["TWINAX_CLUSTER_TEST"] = "1"                          # importing cluster starts nothing
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import caps, images, launcher, l6g_firmware, pairing
with patch("os.makedirs"):
    import core                                                 # the real one, without its folders under /opt


def entry(options):
    return {"lab": "11111111-2222-3333-4444-555555555555", "node": 2, "name": "w", "type": "qemu", "image": "win-10", "cpu": 1,
            "ram": 1024, "ethernet": 1, "console": "vnc", "console_port": 32898,
            "qemu": {"arch": "x86_64", "nic": "e1000", "options": options,
                     "disks": [{"file": "hda.qcow2", "if": "ide", "index": 0, "cdrom": False}]},
            "ports": [{"iface": 0, "mac": "00:50:01:00:02:00", "net_vni": None, "net_remotes": []}]}


FW = {"code": "/fw/CODE.fd", "code_format": "raw", "vars": "/fw/VARS.fd", "vars_format": "raw", "secure": False, "smm": False}


class Launcher(unittest.TestCase):
    def test_uefi_definition_gets_this_machines_firmware(self):
        with tempfile.TemporaryDirectory() as wd:
            tmpl = os.path.join(wd, "VARS.fd")
            with open(tmpl, "wb") as f:
                f.write(b"\0" * 16)
            with patch.object(l6g_firmware, "pick", lambda *a, **k: {**FW, "vars": tmpl}):
                    argv = launcher.qemu_command(entry("-machine type=pc-q35-4.2,accel=kvm -drive if=pflash,format=raw,readonly=on,file=OVMF_CODE.fd"),
                                             {"hda.qcow2": "/a"}, wd)
            self.assertIn("if=pflash,format=raw,unit=0,readonly=on,file=/fw/CODE.fd", argv)
            fmt = "qcow2" if l6g_firmware.is_qcow2(f"{wd}/uefi-vars.fd") else "raw"    # qcow2 where qemu-img runs (P-17)
            self.assertIn(f"if=pflash,format={fmt},unit=1,file={wd}/uefi-vars.fd", argv)
            self.assertNotIn("file=OVMF_CODE.fd", " ".join(argv))
            self.assertNotIn("smm=off", " ".join(argv))

    def test_no_firmware_is_a_launch_error_with_its_sentence(self):
        with patch.object(l6g_firmware, "pick", lambda *a, **k: None):
            with self.assertRaises(launcher.LaunchError) as e:
                launcher.qemu_command(entry("-machine pc -drive if=pflash,file=OVMF_CODE.fd"), {"hda.qcow2": "/a"})
        self.assertIn("UEFI firmware", str(e.exception))

    def test_driver_cd_comes_last_and_the_floppy_goes(self):
        win = "-machine type=pc,accel=kvm -boot order=cd -drive file=/opt/qemu/share/qemu/virtio-win-drivers.img,index=1,if=floppy,readonly"
        argv = launcher.qemu_command(entry(win), {"hda.qcow2": "/a"}, drivers="/cache/firmware/virtio-win/virtio-win.iso")
        self.assertEqual(argv[-4:], ["-drive", "file=/cache/firmware/virtio-win/virtio-win.iso,if=none,id=twinaxdrv,media=cdrom,readonly=on,format=raw",
                                     "-device", "ide-cd,drive=twinaxdrv"])
        self.assertNotIn("if=floppy", " ".join(argv))

    def test_plain_options_are_untouched(self):
        argv = launcher.qemu_command(entry("-machine type=pc,accel=kvm -cpu host"), {"hda.qcow2": "/a"})
        self.assertFalse([a for a in argv if "pflash" in a or "twinaxdrv" in a])

    def test_the_image_cache_takes_the_new_kinds(self):
        self.assertIn("firmware", images.KINDS)
        self.assertIn("agentpkg", images.KINDS)


class Agent(unittest.TestCase):
    def test_caps_report_firmware_and_packaging(self):
        with patch.object(caps, "_l6g", lambda: {"uefi": ["x86_64"], "virtio_win": False, "pkg": "deb"}):
            got = caps._safe(caps._l6g)
        self.assertEqual(got["pkg"], "deb")
        self.assertIn("uefi", caps._l6g())

    def test_extra_routes_reach_the_listener(self):
        seen = {}
        with patch.object(pairing, "_serve", lambda d, port, host, routes, client_ca=None: seen.update(routes)):
            pairing.master_server("/x", lambda a: None, extra={("POST", "/l6g/logs"): "r"})
        self.assertEqual(seen[("POST", "/l6g/logs")], "r")

    def test_the_agent_installs_the_package_its_master_names(self):
        import hashlib, twinax_agent
        pkg = os.path.join(tempfile.mkdtemp(), "x.deb")
        self.addCleanup(shutil.rmtree, os.path.dirname(pkg), True)
        with open(pkg, "wb") as f:
            f.write(b"agent")
        sha = hashlib.sha256(b"agent").hexdigest()                       # the release's own sum is checked (full review, 23)
        a = types.SimpleNamespace(want_ag={"version": "9.9.9", "file": "twinax-agent_9.9.9_all.deb", "size": 3, "sha256": sha},
                                  ag_busy=False, ag_try=-1e9, clock=lambda: 0.0, wall=lambda: 0.0, d=tempfile.mkdtemp(),
                                  busy_now=lambda: "", ag_waits=None,
                                  launcher=types.SimpleNamespace(cache=types.SimpleNamespace(ensure=lambda k, v, f: {"twinax-agent_9.9.9_all.deb": pkg}),
                                                                 lock=threading.Lock(), starts_held=None, run=lambda c: (1, "")))
        self.addCleanup(shutil.rmtree, a.d, True)
        done = []
        with patch.object(twinax_agent.l6g_selfupdate, "install", lambda p, k, v, cur, state=None: done.append((p, k, v, cur)) or "u"), \
             patch.object(twinax_agent.l6g_selfupdate, "packaging", lambda: "deb"), \
             patch.object(twinax_agent.threading, "Thread", lambda target, **kw: types.SimpleNamespace(start=target)):
            twinax_agent.Agent.install_agent(a)
            a.want_ag = {"version": twinax_agent.VERSION, "file": "x", "size": 1}
            a.ag_try = -1e9
            twinax_agent.Agent.install_agent(a)                           # its own version: nothing
        self.assertEqual(done, [(pkg, "deb", "9.9.9", twinax_agent.VERSION)])
        # a cached package whose bytes are not the release's: removed, nothing installed
        a.want_ag, a.ag_try = {"version": "9.9.9", "file": "twinax-agent_9.9.9_all.deb", "size": 3, "sha256": "0" * 64}, -1e9
        with patch.object(twinax_agent.l6g_selfupdate, "install", lambda *x, **k: done.append(x) or "u"), \
             patch.object(twinax_agent.threading, "Thread", lambda target, **kw: types.SimpleNamespace(start=target)):
            twinax_agent.Agent.install_agent(a)
        self.assertEqual(len(done), 1)
        self.assertFalse(os.path.exists(pkg))
        # a failed install's wait (A3): nothing started before it ends
        import json as j, l6g_selfupdate
        with open(os.path.join(a.d, l6g_selfupdate.RESULT_FILE), "w") as f:
            j.dump({"retry": "9.9.9", "after": 600, "tries": 1}, f)
        a.ag_try, started = -1e9, []
        with patch.object(twinax_agent.threading, "Thread", lambda target, **kw: started.append(target) or types.SimpleNamespace(start=lambda: None)):
            twinax_agent.Agent.install_agent(a)
        self.assertEqual(started, [])

    def test_a_version_that_went_back_here_is_never_taken_again_and_is_said(self):
        import json as j, twinax_agent, l6g_selfupdate
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, l6g_selfupdate.RESULT_FILE), "w") as f:
                j.dump({"failed": "9.9.9", "back_on": twinax_agent.VERSION}, f)
            a = types.SimpleNamespace(want_ag={"version": "9.9.9", "file": "f.deb", "size": 3}, ag_busy=False, ag_try=-1e9,
                                      clock=lambda: 0.0, d=d, launcher=types.SimpleNamespace())
            done = []
            with patch.object(twinax_agent.threading, "Thread", lambda target, **kw: done.append(target) or types.SimpleNamespace(start=target)):
                twinax_agent.Agent.install_agent(a)
            self.assertEqual(done, [])
            a = types.SimpleNamespace(results=[], fec_k={}, skew=0.0, d=d, notes=[], wall=lambda: 0.0)
            with patch.object(twinax_agent.caps, "_safe", lambda fn: None):
                notes = twinax_agent.Agent.selfcheck(a)
            self.assertIn(f"agent 9.9.9 did not run here: back on {twinax_agent.VERSION}", notes)

    def test_the_first_answered_heartbeat_is_written_for_the_update_to_see(self):
        import json as j, twinax_agent, l6g_selfupdate
        with tempfile.TemporaryDirectory() as d:
            a = types.SimpleNamespace(d=d, wall=lambda: 123.0)
            for _ in range(2):
                if not getattr(a, "hb_said", False):
                    a.hb_said = True
                    l6g_selfupdate.heartbeat_ok(twinax_agent.VERSION, a.d, a.wall)
            with open(os.path.join(d, l6g_selfupdate.HB_FILE)) as f:
                self.assertEqual(j.load(f)["version"], twinax_agent.VERSION)
        with open(os.path.join(HERE, "..", "..", "agent", "twinax_agent.py"), encoding="utf-8") as f:
            src = f.read()
        beat = src[src.index("    def heartbeat(self):"):src.index("    def answer_console(")]
        self.assertLess(beat.index("self.last_ok = self.clock()"), beat.index("l6g_selfupdate.heartbeat_ok(VERSION, self.d, self.wall)"))


class Master(unittest.TestCase):
    def test_spec_names_the_driver_disk_only_when_asked_and_present(self):
        import clusterspec, l6g_fwstore
        with patch.object(l6g_fwstore, "offer", lambda: {"image": "virtio-win", "file": "virtio-win.iso", "size": 7}):
            self.assertEqual(clusterspec._driver_disk("-drive file=/opt/qemu/share/qemu/virtio-win-drivers.img,if=floppy"),
                             {"file": "virtio-win.iso", "size": 7})
            self.assertIsNone(clusterspec._driver_disk("-machine pc"))
        with patch.object(l6g_fwstore, "offer", lambda: None):
            self.assertIsNone(clusterspec._driver_disk("-drive file=virtio-win-drivers.img,if=floppy"))

    def test_image_route_serves_the_driver_disk_and_agent_packages(self):
        import cluster, l6g_fwstore, l6g_update
        ctl = types.SimpleNamespace()
        with patch.object(l6g_fwstore, "path_of", lambda i, n: ("/fw/virtio-win.iso", 9)), \
             patch.object(l6g_update, "agent_file", lambda v, n, installed=None: ("/r/" + n, 5)):
            self.assertEqual(cluster.Controller.image_file(ctl, "firmware", "virtio-win", "virtio-win.iso"), ("/fw/virtio-win.iso", 9))
            self.assertEqual(cluster.Controller.image_file(ctl, "agentpkg", "0.8.0", "twinax-agent_0.8.0_all.deb")[1], 5)
        with self.assertRaises(ValueError):
            cluster.Controller.image_file(ctl, "secrets", "x", "y")

    def test_members_are_told_of_their_agent_package(self):
        import cluster, l6g_update
        m = types.SimpleNamespace(id="m1", state="healthy", caps={"pkg": "deb"})
        m2 = types.SimpleNamespace(id="m2", state="unreachable", caps={"pkg": "rpm", "agent": "0.7.20"})
        hp = types.SimpleNamespace(id="hp", state="healthy", caps={"pkg": "deb", "agent_port": 8492, "agent": "0.7.0"})
        ctl = types.SimpleNamespace(store=types.SimpleNamespace(all=lambda: [types.SimpleNamespace(id="master", state="healthy", caps={}), hp, m, m2]))
        seen = []
        with patch.object(l6g_update, "installed_version", lambda: "0.4.0"), \
             patch.object(l6g_update, "agent_offer", lambda mid, caps, members=None, installed=None: seen.append(members) or
                          seen.append(installed) or {"version": "0.8.0", "file": "f", "size": 1, "sha256": "x"}):
            self.assertEqual(cluster.Controller.agent_pkg(ctl, m)["version"], "0.8.0")
            self.assertIsNone(cluster.Controller.agent_pkg(ctl, types.SimpleNamespace(id="master", caps={})))
            # this server's own agent comes with the master's update: never offered, never "the first member" (review C19)
            self.assertIsNone(cluster.Controller.agent_pkg(ctl, hp))
        self.assertEqual(seen, [[{"id": "m1", "state": "healthy", "caps": {"pkg": "deb"}},     # every member, for "one first"
                                 {"id": "m2", "state": "unreachable", "caps": {"pkg": "rpm", "agent": "0.7.20"}}],
                                "0.4.0"])                      # the version running here, never the update record's alone
        with patch.object(l6g_update, "agent_offer", lambda mid, caps, members=None: 1 / 0):
            self.assertIsNone(cluster.Controller.agent_pkg(ctl, m))    # never breaks a heartbeat


class Uploads(unittest.TestCase):
    def test_vm_disks_and_appliances_are_taken_and_converted(self):
        import store
        self.assertEqual(store.qemu_dest_name("disk.vdi", None, "hda.qcow2"), "hda.qcow2")
        self.assertEqual(store.qemu_dest_name("app.ova", None, "virtioa.qcow2"), "virtioa.qcow2")
        for ext in (".vdi", ".vhd", ".vhdx"):
            self.assertIn(ext, store.CONVERT_EXT)
        with self.assertRaises(Exception):
            store.qemu_dest_name("x.exe", None, "hda.qcow2")


class MoveIn(unittest.TestCase):
    def test_a_vmware_node_with_its_disks_is_carried_for_conversion(self):
        from movein import common
        with tempfile.TemporaryDirectory() as root:
            proj = os.path.join(root, "home/alice/GNS3/projects/p1")
            vmd = os.path.join(root, "home/alice/vmware/fw")
            os.makedirs(proj)
            os.makedirs(vmd)
            with open(os.path.join(vmd, "fw.vmx"), "w") as f:
                f.write('displayName = "fw"\nscsi0:0.fileName = "fw.vmdk"\nnumvcpus = "2"\nmemsize = "2048"\n')
            for n in ("fw.vmdk", "fw-s001.vmdk"):
                open(os.path.join(vmd, n), "w").close()
            node = {"node_id": "n1", "name": "FW", "node_type": "vmware", "compute_id": "local",
                    "properties": {"vmx_path": "/home/alice/vmware/fw/fw.vmx"}}
            with open(os.path.join(proj, "p1.gns3"), "w") as f:
                json.dump({"type": "topology", "name": "p1", "revision": 9, "topology": {"nodes": [node], "links": []}}, f)
            plan = common.scan(root)
        vm = [i for i in plan.images if i.kind == "vm-node"]
        self.assertEqual(len(vm), 1)
        self.assertEqual(vm[0].info["chains"], [["/home/alice/vmware/fw/fw.vmdk"]])
        self.assertEqual(vm[0].info["machine"]["ram_mb"], 2048)
        disks = sorted(i.path for i in plan.images if i.kind == "vm-disk")
        self.assertEqual(disks, ["/home/alice/vmware/fw/fw-s001.vmdk", "/home/alice/vmware/fw/fw.vmdk"])
        self.assertFalse([c for c in plan.cannot_carry if "FW" in c["name"]])


class ReviewFixes(unittest.TestCase):
    """Review 12-05 (brief L6g2), the shared-file parts."""


    def test_the_service_unit_names_its_kill_mode(self):
        with open(os.path.join(HERE, "..", "..", "twinax.service"), encoding="utf-8") as f:
            unit = f.read()
        self.assertIn("KillMode=mixed", unit)                           # never "none"/"process": no leftovers either

    def test_first_boot_acts_only_on_a_first_install(self):
        with open(os.path.join(HERE, "..", "..", "install.sh"), encoding="utf-8") as f:
            sh = f.read()
        call = [l for l in sh.splitlines() if "l6g_firstboot.py" in l and not l.lstrip().startswith("#")]
        self.assertEqual(len(call), 1)
        self.assertIn('--if-needed $([ "$FRESH" = 1 ] && echo --first-install)', call[0])   # an update: --if-needed alone
        self.assertLess(sh.index("FRESH=$([ -d $D ]"), sh.index("mkdir -p $D"))
        # the mark before data/: a cut between the two still reruns as a first install (third review, item 8)
        self.assertLess(sh.index("touch $O/.first-install"), sh.index("mkdir -p $D"))
        self.assertLess(sh.index("FRESH="), sh.index(call[0]))
        self.assertIn("|| FIRSTBOOT_FAILED=1", call[0])                    # its failure is said at the end (Codex part 3, E16)
        self.assertNotIn("|| true", call[0])


class CaptureTicketWayIn(unittest.TestCase):
    def test_core_lets_the_ticket_route_in_before_sign_in(self):
        with open(os.path.join(HERE, "..", "..", "core.py"), encoding="utf-8") as f:
            src = f.read()
        a, b = src.index('"/l6g/capture/stream"'), src.index("user = whoami(cookie)")
        self.assertLess(a, b)


if __name__ == "__main__":
    unittest.main()

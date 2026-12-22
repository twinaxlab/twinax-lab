"""Lane L8's wiring into the shared files (applied by the lead from eve-removal-L8.patch): images served and listed from
twinax's folder first, a machine offers made-on-use clouds by its caps, every bridge a device joins carries link-local
frames, the editor's network list comes from hostnets.picker; the review fixes (L8b): Dynamips images side by side,
one flood lock per bridge, clouds released on every quiet pass."""
import json, os, shutil, sys, tempfile, threading, types, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import autoplace, cluster, imagepaths, net, twinaxnames, outside  # noqa: E402
from test_clouds import fake_sysfs  # noqa: E402
from test_launcher import Base  # noqa: E402


class Images(unittest.TestCase):
    def test_the_master_serves_twinax_folder_first(self):
        with tempfile.TemporaryDirectory() as t:
            root = os.path.join(t, "images")
            os.makedirs(os.path.join(root, "qemu", "vios-1"))
            with open(os.path.join(root, "qemu", "vios-1", "virtioa.qcow2"), "wb") as f:
                f.write(b"q" * 10)
            with mock.patch.object(imagepaths, "IMAGES_ROOT", root):
                ctl = cluster.Controller(os.path.join(t, "cl"))                 # the default folders, not a test's own
                self.assertEqual(ctl.image_file("qemu", "vios-1", "virtioa.qcow2"),
                                 (os.path.join(root, "qemu", "vios-1", "virtioa.qcow2"), 10))
                with self.assertRaises(FileNotFoundError):
                    ctl.image_file("qemu", "vios-1", "hdb.qcow2")
                with self.assertRaises(ValueError):
                    ctl.image_file("qemu", "vios-1", "../x")
                self.assertEqual(ctl.iourc, os.path.join(root, "iol", "bin", "iourc"))

    def test_dynamips_images_are_served_side_by_side(self):
        if "dynamips" not in cluster.IMAGE_KINDS:
            self.skipTest("lane L6a2's Dynamips builder (eve-removal-L6a2.patch) is not applied to this tree")
        with tempfile.TemporaryDirectory() as t:
            root = os.path.join(t, "images")
            os.makedirs(os.path.join(root, "dynamips"))
            with open(os.path.join(root, "dynamips", "c7200-adv.image"), "wb") as f:
                f.write(b"12345")
            with mock.patch.object(imagepaths, "IMAGES_ROOT", root):
                ctl = cluster.Controller(os.path.join(t, "cl"))
                self.assertEqual(ctl.image_file("dynamips", "bin", "c7200-adv.image"), (os.path.join(root, "dynamips", "c7200-adv.image"), 5))
                with self.assertRaises(ValueError):
                    ctl.image_file("dynamips", "bin", "../iol")


class Offers(unittest.TestCase):
    def test_a_machine_offers_clouds_made_on_use(self):
        m = {"id": "member-1", "caps": {"outside": [{"tag": "private:*", "usable": True}, {"tag": "card:eno1", "usable": True},
                                                    {"tag": "pnet1", "usable": False}]}}
        self.assertEqual(autoplace._no_outside(m, {"outside": ["private:3", "card:eno1", "card:eth9", "pnet1"]}), ["card:eth9", "pnet1"])


class Flood(unittest.TestCase):
    def test_a_frame_from_a_tunnel_is_never_mirrored_into_another_tunnel(self):
        """Full review 12-06, B1: across three machines the tunnels' split horizon did not apply to tc mirrors: a
        LACPDU went A->B->C->A for ever. A tunnel (an isolated port) mirrors to the local ports only."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        os.makedirs(os.path.join(d, "nb77", "bridge"))
        with open(os.path.join(d, "nb77", "bridge", "group_fwd_mask"), "w") as f:
            f.write("0x0")
        with open(os.path.join(d, "nb77", "bridge", "stp_state"), "w") as f:
            f.write("0")
        for p, iso in (("nt1", "0"), ("nt2", "0"), ("nx77a", "1"), ("nx77b", "1")):
            os.makedirs(os.path.join(d, "nb77", "brif", p))
            with open(os.path.join(d, "nb77", "brif", p, "isolated"), "w") as f:
                f.write(iso + "\n")
        cmds = outside.flood_cmds("nb77", lambda c: (0, "[]" if "-j" in c else "clsact"), sysfs=d)
        def targets(src):
            return {c[i + 1] for c in cmds if c[:3] == ["tc", "filter", "replace"] and c[4] == src for i, w in enumerate(c) if w == "dev"} - {src}
        self.assertEqual(targets("nx77a"), {"nt1", "nt2"})                   # a tunnel: the local ports only
        self.assertEqual(targets("nt1"), {"nt2", "nx77a", "nx77b"})          # a local port: every other port

    def test_every_owned_bridge_a_device_joins_gets_the_flood(self):
        calls = []
        n = net.Net(run=lambda cmd: (0, ""), outside=lambda tag: {"nat": outside.names("nat")["bridge"], "default": "br0"}[tag])
        entry = {"lab": "0123456789abcdef", "node": 1, "type": "qemu",
                 "ports": [{"iface": 0, "net_vni": 77, "net_ends": 3}, {"iface": 1, "outside": "nat"},
                           {"iface": 2, "outside": "default"}]}
        with mock.patch.object(outside, "flood", lambda br, run: calls.append(br) or []):
            n.wire(entry)
        self.assertEqual(sorted(calls), sorted(["nb77", outside.names("nat")["bridge"]]))   # never the host's own br0


class FloodLock(unittest.TestCase):
    """Two devices wired onto one network at once: the flood filters end up naming every port (one lock per bridge around
    the list of its ports and their filters)."""

    def test_concurrent_wires_leave_every_port_flooding_to_every_other(self):
        lab = "0123456789abcdef"
        first = twinaxnames.tap(lab, 1, 0)
        d = fake_sysfs({"nb77": {"type": 1, "bridge": {"group_fwd_mask": "0xfff8", "stp_state": 0}, "brif": [first]}})
        self.addCleanup(shutil.rmtree, d)
        filters, mu = {}, threading.Lock()
        listed, b_done, paused = threading.Event(), threading.Event(), []

        def run(cmd):
            c = list(cmd)
            if c[:4] == ["ip", "link", "set", "dev"] and len(c) > 6 and c[5] == "master":
                open(os.path.join(d, c[6], "brif", c[4]), "w").close()
            elif c[:4] == ["tc", "-j", "filter", "show"]:
                with mu:
                    return 0, json.dumps([{"pref": p} for p in filters.get(c[5], {})])
            elif c[:3] == ["tc", "qdisc", "show"]:
                return 0, "qdisc clsact ffff: parent ffff:fff1"
            elif c[:3] == ["tc", "filter", "replace"]:
                if threading.current_thread().name == "A" and not paused:
                    paused.append(1)
                    listed.set()                                  # A has listed the ports: B wires its device now
                    b_done.wait(1.0)                              # without the lock B finishes here first
                with mu:
                    filters.setdefault(c[4], {})[int(c[7])] = {c[i + 1] for i, w in enumerate(c) if w == "dev"} - {c[4]}
            elif c[:3] == ["tc", "filter", "del"]:
                with mu:
                    filters.get(c[4], {}).pop(int(c[7]), None)
            return 0, ""
        n = net.Net(run=run)

        def wire(node):
            n.wire({"lab": lab, "node": node, "type": "qemu", "ports": [{"iface": 0, "net_vni": 77, "net_ends": 3}]})

        def b():
            listed.wait(2.0)
            wire(3)
            b_done.set()
        with mock.patch.object(outside, "SYSFS", d):
            ts = [threading.Thread(target=wire, args=(2,), name="A"), threading.Thread(target=b, name="B")]
            for t in ts:
                t.start()
            for t in ts:
                t.join(10)
        ports = sorted(os.listdir(os.path.join(d, "nb77", "brif")))
        self.assertEqual(len(ports), 3)
        for p in ports:                                           # LACP (group 2) from each port reaches the two others
            self.assertEqual(filters[p][outside.FLOOD_PREF + 2], set(ports) - {p}, p)


class ReleasePass(Base):
    def test_every_quiet_pass_releases_clouds_and_the_first_forgets_stale_bindings(self):
        L = self.launcher()
        seen = []
        L._clouds = types.SimpleNamespace(release_unused=lambda: seen.append("release") or [],
                                          forget_stale=lambda: seen.append("stale") or [])
        L.reconcile([])
        L.reconcile([])                                           # nothing swept (a crashed device's tap was gone already)
        self.assertEqual(seen, ["stale", "release", "release"])
        L.jobs[("x", 1)] = types.SimpleNamespace(is_alive=lambda: True)
        L.reconcile([])                                           # a start is wiring its taps: nothing taken down meanwhile
        self.assertEqual(seen, ["stale", "release", "release"])

    def test_a_release_that_raises_never_stops_the_pass(self):
        L = self.launcher()

        def boom():
            raise RuntimeError("host gone")
        L._clouds = types.SimpleNamespace(release_unused=boom, forget_stale=lambda: [])
        with self.assertLogs("twinax-agent", "ERROR"):
            L.reconcile([])


if __name__ == "__main__":
    unittest.main()

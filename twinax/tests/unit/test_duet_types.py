"""Duet's findings on the device types (final audit, 12-26): red on the code before."""
import os, subprocess, sys, tempfile, types, unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(os.path.dirname(__file__), "..", ".."), os.path.join(os.path.dirname(__file__), "..", "..", "agent")]
import own_modules
OWN = own_modules.Own()
with patch("os.makedirs"):
    import core
import checks, day0, devdefs, store
from eveapi import ifnames
setUpModule, tearDownModule = OWN.done()


class OwnType(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for p in (patch.object(store, "CUSTOM_DIR", d.name), patch.object(devdefs, "CUSTOM", Path(d.name)), patch.object(core, "need_admin", lambda u: None),
                  patch.object(store.imagepaths, "IMAGES_ROOT", d.name + "/images")):
            p.start()
            self.addCleanup(p.stop)
        store._cache.pop("tpl", None)
        self.addCleanup(store._cache.pop, "tpl", None)

    def add(self, name, base):
        return store.templates_add(types.SimpleNamespace(user={}, body={"name": name, "base": base, "description": name}))

    def test_its_ports_and_its_commands_are_those_of_the_type_it_was_made_from(self):
        """D-104: a type made from a Nexus had e0, e1 for Mgmt0, E1/1: a cable landed on the wrong port."""
        for base in ("nxosv9k", "veos", "bigip", "viosl2", "csr1000vng"):
            name = "my" + base[:5].strip("0123456789")
            self.add(name, base)
            node = {"type": "qemu", "ethernet": 6}
            self.assertEqual(ifnames.ethernets({**node, "template": name}, devdefs.get(name, "GenuineIntel")),
                             ifnames.ethernets({**node, "template": base}, devdefs.get(base, "GenuineIntel")), base)
            self.assertEqual(day0.family({"template": name, "type": "qemu"}), day0.family({"template": base, "type": "qemu"}))
            self.assertEqual(checks.family_of({"template": name}), checks.family_of({"template": base}))
        self.add("second", "myveos")                      # made from one of your own: still the built-in's
        self.assertEqual(devdefs.based_on("second"), "veos")

    def test_only_a_virtual_machine_can_be_one(self):
        """D-103: made, said to be in the list, and never listed or never started."""
        for base in ("c7200", "iol", "vpcs", "docker"):
            with self.assertRaises(core.Fail) as e:
                self.add("mine", base)
            self.assertEqual(e.exception.code, 400)
        self.assertEqual(store.custom_list(), [])


class Shipped(unittest.TestCase):
    def get(self, name, vendor="GenuineIntel"):
        return devdefs.get(name, vendor)

    def test_sonic(self):
        d = self.get("sonicsw")
        names = ifnames.from_definition(d["eth_name"], d["eth_format"], 40)
        self.assertEqual(names[:4] + names[32:34], ["eth0", "Ethernet0", "Ethernet4", "Ethernet8", "Ethernet124", "Ethernet128"])
        self.assertEqual(len(set(names)), 40)

    def test_what_the_makers_ask_for(self):
        for n in ("generic", "newimage"):
            for v in ("GenuineIntel", "AuthenticAMD"):
                self.assertIn("-cpu host", self.get(n, v)["qemu_options"])
        self.assertGreaterEqual(self.get("sophosxg")["ram"], 4096)
        self.assertEqual(self.get("c9800cl")["ram"], 8192)
        self.assertEqual((self.get("esxi")["qemu_nic"], self.get("esxi")["ram"]), ("e1000e", 8192))
        self.assertEqual(self.get("win")["cpu"], 2)
        self.assertIn("Windows 11", self.get("win")["note"])
        for p in devdefs.DEVICES.glob("*.yaml"):
            if "vmx=on" in p.read_text():
                self.assertEqual(self.get(p.stem, "AuthenticAMD").get("needs_cpu"), "intel", p.stem)

    def test_an_intel_only_device_is_refused_on_amd(self):
        import clusterspec, live
        view = {"nodes": {1: {"template": "vjunosrouter", "type": "qemu"}}, "networks": {}}
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(placement=types.SimpleNamespace(lab=lambda i: {"1": "m"})))
        with patch.object(live, "dyn_view", lambda lab, v: v), patch.object(live.unl, "view", lambda t: view), \
                patch.object(live, "_cpu_vendor_of", lambda cl, m: "AuthenticAMD"):
            with self.assertRaisesRegex(clusterspec.SpecError, "Intel"):
                live._remote_spec(types.SimpleNamespace(tree=None), "x", 1, 1, None, cl)


class LinuxMachine(unittest.TestCase):
    def test_the_script_finds_the_card_by_its_place(self):
        """D-105: "ip addr add ... dev eth0" on a machine whose first card is ens3."""
        port = {"desc": "to R1", "prefix": 24, "gw": None}
        attrs = {"template": "linux", "type": "qemu"}
        d = {"host": "PC", "ports": [{**port, "name": day0.port_name("linux", attrs, i, f"eth{i}"), "ip": f"10.0.{i}.1"} for i in (0, 1)]}
        text = day0.r_linux(d)
        self.assertNotIn("eth0", text)
        with tempfile.TemporaryDirectory() as t:
            for name, n in (("ens10", 11), ("ens3", 2), ("lo", 1), ("ens4", 3)):
                os.makedirs(f"{t}/{name}" + ("" if name == "lo" else "/device"))
                Path(f"{t}/{name}/ifindex").write_text(f"{n}\n")
            text = text.replace("/sys/class/net", t).replace("hostname PC", ":").replace("ip addr", "echo addr").replace("ip link", "echo link")
            out = subprocess.run(["sh", "-c", text], capture_output=True, text=True, timeout=20).stdout
        self.assertEqual(out.splitlines()[::2], ["addr add 10.0.0.1/24 dev ens3", "addr add 10.0.1.1/24 dev ens4"])
        self.assertEqual(day0.port_name("linux", {"template": "docker", "type": "docker"}, 0, "eth0"), "eth0")


if __name__ == "__main__":
    unittest.main()

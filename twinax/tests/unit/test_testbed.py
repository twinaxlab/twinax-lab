"""F29 (release order G step 2): a lab as a pyATS testbed. Each device is reached on its console port on the server; its saved
login is written, else none (never a prompt when the file is loaded); the ports are those of the running copy, else the asker's."""
import os, subprocess, sys, tempfile, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from labyaml.yamlsub import loads  # noqa: E402


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


D = tempfile.mkdtemp()
core = types.ModuleType("core")
core.DATA, core.LABS, core.Fail, core.EXTRA_ROUTES, core.TICKS = D, D + "/labs", Fail, {}, []
for n in ("eve", "need_lab", "lab_uuid", "lab_nodes", "lab_paths", "console_io", "need_admin"):
    setattr(core, n, lambda *a, **k: None)
core.console_port_of = lambda lab, node, tenant=None: 32768 + 128 * int(tenant or 0) + int(node)
core.tool = lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="")
with patch.dict(sys.modules, {"core": core, "conrecm": types.ModuleType("conrecm")}):
    import importlib.util
    spec = importlib.util.spec_from_file_location("auto_testbed_test", os.path.join(os.path.dirname(__file__), "..", "..", "auto.py"))
    auto = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(auto)
    except Exception:                            # the module's tail wires routes this stand-in core does not carry
        if not hasattr(auto, "testbed"):
            raise

NODES = {"1": {"name": "R1", "template": "iol", "image": "x86_64_crb_linux-adventerprisek9-ms.bin", "type": "iol"},
         "2": {"name": "SW1", "template": "iol", "image": "x86_64_crb_linux_l2-adventerprisek9-ms.bin", "type": "iol"},
         "3": {"name": "FW", "template": "asav", "type": "qemu"},
         "4": {"name": "R1", "template": "veos", "type": "qemu"},
         "5": {"name": "PC1", "template": "vpcs", "type": "vpcs"},
         "6": {"name": "srv", "template": "nginx-x", "type": "docker"}}


class Testbed(unittest.TestCase):
    def run_it(self, running_pod=None, push=None, host="lab.example:8443"):
        c = types.SimpleNamespace(user={"tenant": 2, "username": "u"}, cookie="", q={},
                                  handler=types.SimpleNamespace(headers={"Host": host}))
        live = types.ModuleType("live")
        live.running_pod_of = lambda lab_id: running_pod
        with patch.object(auto, "need_lab", lambda u: "/class/ipsec.yaml"), patch.object(auto, "lab_uuid", lambda l, c: "LID"), \
                patch.object(auto, "lab_nodes", lambda l: NODES), patch.object(auto, "load", lambda p: {"push": push or {}}), \
                patch.dict(sys.modules, {"live": live}):
            got = auto.testbed(c)
        return got, loads(got["text"])

    def test_every_device_on_its_console_with_its_os(self):
        got, y = self.run_it()
        self.assertEqual(got["name"], "ipsec-testbed.yaml")
        dev = y["devices"]
        self.assertEqual(sorted(dev), ["FW", "PC1", "R1", "R1-4", "SW1", "srv"])   # a second R1 keeps its own entry
        self.assertEqual((dev["R1"]["os"], dev["R1"]["type"]), ("ios", "router"))
        self.assertEqual((dev["SW1"]["os"], dev["SW1"]["type"]), ("ios", "switch"))      # an IOL layer-2 image
        self.assertEqual((dev["FW"]["os"], dev["R1-4"]["os"], dev["PC1"]["os"], dev["srv"]["os"]), ("asa", "eos", "generic", "linux"))
        self.assertEqual(dev["R1"]["connections"]["cli"], {"protocol": "telnet", "ip": "lab.example", "port": 32768 + 256 + 1})

    def test_the_running_copy_gives_the_ports(self):
        _, y = self.run_it(running_pod=5)
        self.assertEqual(y["devices"]["FW"]["connections"]["cli"]["port"], 32768 + 128 * 5 + 3)

    def test_saved_login_written_else_none(self):
        _, y = self.run_it(push={"1": {"user": "cisco", "password": "p'w: #x", "enable": "en"}})
        self.assertEqual(y["devices"]["R1"]["credentials"], {"default": {"username": "cisco", "password": "p'w: #x"}, "enable": {"password": "en"}})
        self.assertNotIn("credentials", y["devices"]["SW1"])
        self.assertNotIn("credentials", y["testbed"])                   # %ASK{} there made pyATS wait on the keyboard at load

    def test_ipv6_host_and_no_host(self):
        _, y = self.run_it(host="[fd00::5]:443")
        self.assertEqual(y["devices"]["R1"]["connections"]["cli"]["ip"], "fd00::5")
        _, y = self.run_it(host="")
        self.assertEqual(y["devices"]["R1"]["connections"]["cli"]["ip"], "127.0.0.1")

    def test_other_yaml_readers_agree(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        got, y = self.run_it(push={"1": {"user": "a", "password": "yes"}})
        self.assertEqual(yaml.safe_load(got["text"]), y)                # "yes" stays text, never true

    def test_a_name_that_is_also_the_made_up_one_ends(self):
        """Final audit B-005: devices R, R-3 and R (id 3): the third's own number was taken too, and the download never ended."""
        code = f"import sys; sys.path[:0] = {[os.path.dirname(os.path.abspath(__file__))]!r}; import test_testbed as t; " \
               "a = {'template': 'iol'}; y = t.loads(t.auto.testbed_text('L', 'h', [('R', {**a, 'id': '1'}, 1, None), ('R-3', {**a, 'id': '2'}, 2, None), " \
               "('R', {**a, 'id': '3'}, 3, None), ('R', {**a, 'id': '3'}, 4, None)])); print(sorted((k, d['connections']['cli']['port']) for k, d in y['devices'].items()))"
        try:
            out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("the testbed never ends")
        self.assertEqual(out.stdout.strip(), "[('R', 1), ('R-3', 2), ('R-3-2', 3), ('R-3-3', 4)]", out.stderr)


if __name__ == "__main__":
    unittest.main()

"""The browser inside a lab without a container engine (labbrowser.py, audit 12-08, M64): its image from twinax's own
store, run by the OCI runtime in a unit of its own with the limits the engine gave it, on a fresh layer each time, and
nothing of it left after a stop. The run itself is proven live (server-1, see the merged audit list, M64)."""
import os, sys, tempfile, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import ctr, ctrimage, labbrowser


class Browser(unittest.TestCase):
    def test_its_configuration_is_the_engines_run_of_that_image(self):
        spec = labbrowser.config({"key": "k", "cmd": ["/init"], "env": ["HOME=/config"], "cwd": "/"})
        self.assertFalse(spec["process"]["terminal"])
        self.assertEqual(spec["process"]["args"], ["/init"])
        self.assertTrue({"HOME=/config", "PUID=1000", "PGID=1000"} <= set(spec["process"]["env"]))
        shm = next(m for m in spec["mounts"] if m["destination"] == "/dev/shm")
        self.assertIn("size=262144k", shm["options"])
        self.assertEqual(len([o for o in shm["options"] if o.startswith("size=")]), 1)
        nets = [n for n in spec["linux"]["namespaces"] if n["type"] == "network"]
        self.assertEqual(nets, [{"type": "network", "path": "/run/netns/evp-browser"}])

    def test_the_image_is_got_in_the_background_and_a_failure_is_kept(self):
        class Store:
            def pull(self, image):
                raise RuntimeError("no internet")
        t = labbrowser.pull(Store())
        t.join(5)
        self.assertEqual(t.error, "no internet")

    def test_a_stop_takes_everything_and_never_raises(self):
        asked = []
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "run", "upper"))
            labbrowser.stop(d, lambda argv: asked.append(argv) or (1, "not there"))
            self.assertFalse(os.path.exists(os.path.join(d, "run")))
        self.assertEqual(asked[:2], [["systemctl", "stop", "twinax-lab-browser"], ["systemctl", "reset-failed", "twinax-lab-browser"]])

    def _started(self, d):
        asked, info = [], {"key": "k", "cmd": ["/init"], "env": [], "cwd": "/"}
        def run(argv):
            asked.append(argv)
            if argv[0] == "tar":                                     # an image as they come: its hosts file is empty
                os.makedirs(os.path.join(argv[argv.index("-C") + 1], "etc"))
            return 0, ""
        with patch.object(ctr, "runtime", lambda: ("crun", "/usr/bin/crun")), \
                patch.object(ctrimage, "ensure", lambda *a, **k: info):
            os.makedirs(os.path.join(d, "image")); os.makedirs(os.path.join(d, "k")); open(os.path.join(d, "k", "rootfs.tar"), "w").close()
            labbrowser.start(None, d, d, run)
        return asked

    def test_its_image_is_unpacked_by_the_code_that_names_localhost(self):
        """Found live 12-27: its viewer's program ended with "cannot resolve listen address 'localhost'": a page with no picture."""
        with tempfile.TemporaryDirectory() as d:
            self._started(d)
            self.assertIn("127.0.0.1\tlocalhost", open(os.path.join(d, "image", "k", "etc", "hosts")).read())

    def test_a_close_never_waits_for_its_programs(self):
        """Found live 12-27: its init does not end when asked, and closing the browser took the service manager's 90 s."""
        with tempfile.TemporaryDirectory() as d:
            unit = next(a for a in self._started(d) if a[0] == "systemd-run")
        own = unit[:unit.index("/usr/bin/crun")]
        self.assertIn("KillSignal=SIGKILL", own)              # a stop timeout instead: Fedora aborts each program, a crash file per one

    def test_the_web_route_never_calls_a_container_engine(self):
        src = open(os.path.join(HERE, "..", "..", "web.py"), encoding="utf-8").read()
        part = src[src.index('# ---------------------------------------------------------------- browser inside the lab'):src.index("def browser_tick")]
        self.assertNotIn("docker", part.lower().replace("docker's", ""))
        self.assertIn("labbrowser.start(store, ctr_root, base, _b_run)", part)


if __name__ == "__main__":
    unittest.main()

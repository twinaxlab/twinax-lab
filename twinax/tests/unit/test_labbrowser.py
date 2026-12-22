"""The browser inside a lab without a container engine (labbrowser.py, audit 12-08, M64): its image from twinax's own
store, run by the OCI runtime in a unit of its own with the limits the engine gave it, on a fresh layer each time, and
nothing of it left after a stop. The run itself is proven live (server-1, see the merged audit list, M64)."""
import os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import labbrowser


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

    def test_the_web_route_never_calls_a_container_engine(self):
        src = open(os.path.join(HERE, "..", "..", "web.py"), encoding="utf-8").read()
        part = src[src.index('# ---------------------------------------------------------------- browser inside the lab'):src.index("def browser_tick")]
        self.assertNotIn("docker", part.lower().replace("docker's", ""))
        self.assertIn("labbrowser.start(store, ctr_root, base, _b_run)", part)


if __name__ == "__main__":
    unittest.main()

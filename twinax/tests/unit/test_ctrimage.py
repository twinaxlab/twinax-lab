"""A container image as files for the members (ctrimage.py), and the launch spec of a container (clusterspec)."""
import json, os, sys, tempfile, types, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import clusterspec, ctrimage

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


class Engine:
    """The image engine's API, as far as ctrimage uses it."""
    def __init__(self):
        self.calls, self.id, self.have = [], "sha256:aaa111222333444555", True

    def __call__(self, method, path, body=None, out=None, timeout=900):
        if path == "/info":                                       # asked once per engine (where its names file is): not counted
            return (200, {"DockerRootDir": self.root, "Driver": "overlay2"}) if getattr(self, "root", None) else (200, {})
        self.calls.append((method, path))
        if path.startswith("/images/"):
            if not self.have:
                return 404, {"message": "No such image"}
            return 200, {"Id": self.id, "Config": {"Entrypoint": None, "Cmd": ["/bin/sh"], "Env": ["PATH=/bin"], "WorkingDir": ""}}
        if path == "/containers/create":
            assert body == {"Image": "alpine:3.20", "Cmd": ["true"]}, body
            return 201, {"Id": "c0ffee"}
        if path.endswith("/export"):
            open(out, "w").write("files")
            return 200, ""
        return 204, {}


class Export(unittest.TestCase):
    def test_an_image_is_exported_once_per_version_with_what_it_runs(self):
        root, eng, clock = tempfile.mkdtemp(), Engine(), [100.0]
        ensure = lambda image: ctrimage.ensure(image, root, eng, now=lambda: clock[0])
        got = ensure("alpine:3.20")
        self.assertEqual(got, {"key": "alpine_3.20-aaa111222333", "files": [{"file": "rootfs.tar", "size": 5}], "cmd": ["/bin/sh"], "env": ["PATH=/bin"], "cwd": "/"})
        self.assertIn(("DELETE", "/containers/c0ffee?force=1"), eng.calls)            # the helper container never stays
        exports = lambda: len([c for c in eng.calls if c[1].endswith("/export")])
        self.assertEqual(eng.calls[0], ("GET", "/images/alpine:3.20/json"))
        n = exports()
        self.assertEqual(ensure("alpine:3.20"), got)
        self.assertEqual(len(eng.calls), 4)                                           # a moment later (a lab of twelve): the engine is not even asked
        clock[0] += ctrimage.FRESH_S + 1
        self.assertEqual(ensure("alpine:3.20"), got)
        self.assertEqual(exports(), n)                                                # same version: one question, nothing exported again
        self.assertEqual(len(eng.calls), 4 + 1)
        clock[0] += ctrimage.FRESH_S + 1
        eng.id = "sha256:bbb111222333444555"                                          # the name now means another image
        self.assertEqual(ensure("alpine:3.20")["key"], "alpine_3.20-bbb111222333")
        self.assertEqual(exports(), n + 1)
        self.assertEqual(os.listdir(root), ["alpine_3.20-bbb111222333"])              # the earlier version's files are not kept here

    def test_while_the_engines_names_are_unchanged_the_answer_is_given_again_at_any_age(self):
        root, eng, clock = tempfile.mkdtemp(), Engine(), [100.0]
        eng.root = tempfile.mkdtemp()
        names = os.path.join(eng.root, "image", "overlay2", "repositories.json")
        os.makedirs(os.path.dirname(names)); open(names, "w").write('{"Repositories": {}}')
        ensure = lambda: ctrimage.ensure("alpine:3.20", root, eng, now=lambda: clock[0])
        got = ensure()
        asked = len(eng.calls)
        clock[0] += 10 * ctrimage.FRESH_S                                              # the first start of the next lab, minutes later
        self.assertEqual(ensure(), got)
        self.assertEqual(len(eng.calls), asked)                                       # not asked: nothing was pulled or tagged
        open(names, "w").write('{"Repositories": {"alpine": {}}}')                    # a pull or a tag: asked again at once
        eng.id = "sha256:bbb111222333444555"
        self.assertEqual(ensure()["key"], "alpine_3.20-bbb111222333")

    def test_an_export_whose_image_is_gone_from_every_store_is_still_used(self):
        """Recheck2 R2 (12-09): an image built in EVE's Docker has no other copy once Docker is gone; its export (kept on
        disk, or brought back by a restore) was never read: "not on this server", the device could not start."""
        root, eng, clock = tempfile.mkdtemp(), Engine(), [100.0]
        got = ctrimage.ensure("alpine:3.20", root, eng, now=lambda: clock[0])
        ctrimage._recent.clear()                                                      # the service restarted
        eng.have = False                                                              # the engine has it no more
        self.assertEqual(ctrimage.ensure("alpine:3.20", root, eng, now=lambda: clock[0]), got)
        self.assertEqual(ctrimage.ensure("alpine:3.20", root, lambda *a, **k: (0, "refused"), now=lambda: clock[0]), got)
        with self.assertRaises(ctrimage.ImageError):                                  # another name, same folder name: never
            ctrimage.ensure("alpine_3.20", root, eng, now=lambda: clock[0])           # taken for it (recheck3 note)
        os.remove(os.path.join(root, got["key"], "meta.json"))                        # half an export is never used
        with self.assertRaises(ctrimage.ImageError):
            ctrimage.ensure("alpine:3.20", root, eng, now=lambda: clock[0])

    def test_absent_only_when_it_is_surely_nowhere(self):
        """Owner, 12-20: a missing image holds back its own device only, so a start knows it before it counts memory. In doubt the
        device's own start says what is wrong (a slow engine may have the image)."""
        from unittest.mock import patch
        eng, root, no = Engine(), tempfile.mkdtemp(), types.SimpleNamespace(inspect=lambda image: None)
        absent = lambda api, image="alpine:3.20", store=no: ctrimage.absent({image}, root, api, store) == {image}
        self.assertFalse(absent(eng))                                                 # the engine has it
        eng.have = False
        self.assertTrue(absent(eng))
        self.assertFalse(absent(eng, store=types.SimpleNamespace(inspect=lambda image: {"Id": "x"})))        # twinax's own store has it
        down = lambda *a, **k: (0, "Connection refused")
        with patch.object(ctrimage, "engine_here", lambda: False):
            self.assertTrue(absent(down))                                             # no engine was ever on this server
        with patch.object(ctrimage, "engine_here", lambda: True):
            self.assertTrue(absent(down))                                             # nothing listens: the start that follows gets none either
            self.assertFalse(absent(lambda *a, **k: (0, "timed out")))
        self.assertFalse(absent(lambda *a, **k: (500, "boom")))
        asked = []
        ctrimage.absent({"a:1", "b:1", "c:1"}, root, lambda *a, **k: asked.append(a) or (0, "timed out"), no)
        self.assertEqual(len(asked), 1)                                               # a silent engine is waited for once, not per image
        self.assertFalse(absent(eng, image="::"))                                     # no such name: its start says it
        eng.have = True
        ctrimage.ensure("alpine:3.20", root, eng, store=types.SimpleNamespace(inspect=lambda image: None, stamp=lambda: 1))
        eng.have = False
        self.assertFalse(absent(eng))                                                 # its export is the one copy left

    def test_names_and_refusals(self):
        self.assertEqual(ctrimage.key("registry.example/net/tools:1.2"), "registry.example_net_tools_1.2")
        with self.assertRaises(ctrimage.ImageError):
            ctrimage.key("")
        eng = Engine(); eng.have = False
        with self.assertRaises(ctrimage.ImageError) as e:
            ctrimage.ensure("nothere:1", tempfile.mkdtemp(), eng)
        self.assertIn("is not on this server", str(e.exception))
        from unittest.mock import patch
        with patch.object(ctrimage, "engine_here", lambda: True):                     # a server with an engine (EVE's) that is down:
            with self.assertRaises(ctrimage.ImageError) as e:                         # said as that, not as a missing image
                ctrimage.ensure("alpine:3.20", tempfile.mkdtemp(), lambda *a, **k: (0, "Connection refused"))
        self.assertIn("did not answer", str(e.exception))
        # the image first: a missing image said only "engine did not answer" (look audit prep 12-14, server-1 after EVE)
        self.assertTrue(str(e.exception).startswith("image alpine:3.20 is not in twinax's image store"), str(e.exception))
        with patch.object(ctrimage, "engine_here", lambda: True):                     # an engine that answered with an error
            with self.assertRaises(ctrimage.ImageError) as e:                         # is not "did not answer" (review ar20 item 5)
                ctrimage.ensure("alpine:3.20", tempfile.mkdtemp(), lambda *a, **k: (500, {"message": "boom"}))
        self.assertIn("answered 500", str(e.exception))


class Spec(unittest.TestCase):
    VIEW = {"nodes": {9: {"id": 9, "name": "C1", "type": "docker", "template": "docker", "image": "alpine:3.20", "console": "telnet", "cpu": "1", "ram": "256",
                           "ethernet": "2", "interfaces": {0: {"network_id": 1}, 1: {"network_id": 0}}}}, "networks": {1: {"id": 1}}}
    CTR = {"key": "alpine_3.20", "files": [{"file": "rootfs.tar", "size": 5}], "cmd": ["/bin/sh"], "env": [], "cwd": "/"}

    def test_container_golden(self):
        s = clusterspec.build(LAB, self.VIEW, 9, 1, {}, 32905, {"9": "sat1"}, {"master": "10.0.0.1"}.get, lambda k, i: self.CTR if k == "ctr" else [])
        self.assertEqual((s["type"], s["image"], s["ram"], s["cpu"], s["ethernet"], s["ctr"]), ("docker", "alpine:3.20", 256, 1, 2, self.CTR))
        self.assertEqual([p["iface"] for p in s["ports"]], [0, 1])
        self.assertEqual(s["ports"][0]["mac"], "50:01:00:09:00:00")
        self.assertIsNotNone(s["ports"][0]["net_vni"])

    def test_an_image_that_cannot_be_had_says_why(self):
        def files(kind, image):
            raise clusterspec.SpecError("image alpine:3.20 is not on this server")
        with self.assertRaises(clusterspec.SpecError) as e:
            clusterspec.build(LAB, self.VIEW, 9, 1, {}, 32905, {"9": "sat1"}, {}.get, files)
        self.assertIn("is not on this server", str(e.exception))


if __name__ == "__main__":
    unittest.main()

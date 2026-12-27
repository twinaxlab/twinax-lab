"""DEC-A item 1: the image store's container images come from twinax's own registry client (registry.py, lane L5), with no
container engine: search, pull, list, remove and load say the same `docker` words and read the same answers, names and
tags as before. EVE's Docker, while it is installed, is still listed and removed from; without it nothing changes."""
import contextlib, importlib.util, io, json, os, shutil, subprocess, sys, tempfile, types, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, ROOT)
import registry  # noqa: E402


class Fail(Exception):
    def __init__(self, code=500, msg=""):
        super().__init__(msg)
        self.code, self.msg = code, msg


def load_store():
    fake = types.ModuleType("core")
    fake.EXTRA_ROUTES, fake.Fail = {}, Fail
    fake.__getattr__ = lambda name: mock.MagicMock()
    prev = sys.modules.pop("core", None)
    sys.modules["core"] = fake
    try:
        spec = importlib.util.spec_from_file_location("store_registry_test", os.path.join(ROOT, "store.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    finally:
        sys.modules.pop("core", None)
        if prev is not None:
            sys.modules["core"] = prev
    return m, fake


class Recorder:
    """A registry.Store stand-in: what the command line asked of it."""
    def __init__(self, names=()):
        self.names, self.asked = names if isinstance(names, list) else list(names), []
        self.http = lambda url: (200, None, io.BytesIO(json.dumps({"results": [
            {"name": "nicolaka/netshoot", "description": "a toolbox", "star_count": 900, "is_official": False},
            {"name": "alpine", "description": "small", "star_count": 11000, "is_official": True}]}).encode()))

    def images(self):
        return sorted(self.names)

    def remove(self, name, keep=()):
        self.asked.append(("rmi", name))
        if name not in self.names:
            return False
        self.names.remove(name)
        return True

    def pull(self, image, say):
        self.asked.append(("pull", image))
        say(f"Status: Downloaded newer image for {image}")

    def load(self, path, say):
        self.asked.append(("load", path))
        say("Loaded image: alpine:3.20")


def through(store_mod, fake_store):
    """core.subprocess.run as the store calls it, answered by registry.py's own command line, in this process."""
    def run(cmd, **kw):
        assert cmd[:2] == store_mod.DOCKER, cmd           # never another engine (EVE's Docker went in Part 8)
        out, err = [], io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = registry.main(cmd[2:], store=fake_store, out=out.append)
        return types.SimpleNamespace(returncode=rc, stdout="".join(l + "\n" for l in out), stderr=err.getvalue())
    return run


class NoEngine(unittest.TestCase):
    def setUp(self):
        self.store, self.core = load_store()
        self.tmp = tempfile.mkdtemp(prefix="dec-a-registry-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.core.LABS, self.core.DATA, self.core.jobs = os.path.join(self.tmp, "labs"), self.tmp, {}
        self.core.need_admin = lambda u: None
        os.makedirs(self.core.LABS)
        p = mock.patch.object(self.store.shutil, "which", lambda name: None)        # no Docker on this server
        p.start()
        self.addCleanup(p.stop)

    def test_a_pull_that_ended_between_two_reads_is_seen_at_once(self):
        """G4 live proof: the list was read, a pull started and ended with no read between: the next read lists it."""
        listed = [{"alpine:3.20"}]
        self.core.subprocess = types.SimpleNamespace(run=lambda *a, **k: types.SimpleNamespace(stdout="\n".join(sorted(listed[0]))))
        self.core.jobs = {}
        self.assertEqual(self.store.docker_present(fresh=True), {"alpine:3.20"})
        listed[0] = {"alpine:3.20", "ghcr.io/o/i:1"}
        self.core.jobs = {"1-docker-x": {"proc": types.SimpleNamespace(poll=lambda: 0)}}
        self.assertEqual(self.store.docker_present(), {"alpine:3.20", "ghcr.io/o/i:1"})
        listed[0] = {"alpine:3.20"}
        self.assertEqual(self.store.docker_present(), {"alpine:3.20", "ghcr.io/o/i:1"})       # nothing new ended: the kept list

    def test_the_store_runs_registry_py_not_an_engine(self):
        self.assertEqual(self.store.DOCKER, [sys.executable, os.path.join(os.path.dirname(os.path.abspath(self.store.__file__)), "registry.py")])
        self.assertTrue(os.path.isfile(self.store.DOCKER[1]))

    def test_list_and_remove_on_the_real_command_line(self):
        """registry.py itself, as a process: what it keeps is listed by name:tag; a removed image is gone from the list."""
        oci = os.path.join(self.tmp, "oci")
        os.makedirs(oci)
        with open(os.path.join(oci, "images.json"), "w") as f:
            json.dump({n: {"config": "sha256:" + "0" * 64, "layers": []} for n in ("alpine:3.20", "nicolaka/netshoot:latest",
                                                                                 "quay.io/frrouting/frr:10.2.1")}, f)
        self.core.subprocess = subprocess
        with mock.patch.dict(os.environ, {"TWINAX_OCI_ROOT": oci}):
            self.assertEqual(self.store.docker_present(fresh=True), {"alpine:3.20", "nicolaka/netshoot:latest", "quay.io/frrouting/frr:10.2.1"})
            self.assertEqual(self.store.docker_remove(types.SimpleNamespace(user={}, body={"image": "alpine:3.20"})), {"removed": "alpine:3.20"})
            self.assertEqual(self.store.docker_present(), {"nicolaka/netshoot:latest", "quay.io/frrouting/frr:10.2.1"})
            with self.assertRaises(Fail) as e:                                        # not kept: said, never "removed"
                self.store.docker_remove(types.SimpleNamespace(user={}, body={"image": "alpine:3.20"}))
            self.assertEqual(e.exception.code, 409)
            self.assertIn("No such image: alpine:3.20", e.exception.msg)

    def test_search_pull_and_load_say_the_same_words(self):
        fake = Recorder(["alpine:3.20"])
        self.core.subprocess = types.SimpleNamespace(run=through(self.store, fake), Popen=None, STDOUT=-2)
        got = self.store.docker_search(types.SimpleNamespace(q={"q": "netshoot"}))
        self.assertEqual(got, [{"name": "alpine", "description": "small", "stars": 11000, "official": True},
                               {"name": "nicolaka/netshoot", "description": "a toolbox", "stars": 900, "official": False}])
        started = []
        self.core.subprocess.Popen = lambda cmd, **kw: kw["stdout"].close() or started.append(cmd) or types.SimpleNamespace(poll=lambda: None)
        self.store.docker_pull(types.SimpleNamespace(user={}, body={"image": "alpine:3.20"}))
        self.assertEqual(started, [self.store.DOCKER + ["pull", "alpine:3.20"]])
        self.assertEqual(registry.main(started[0][2:], store=fake, out=lambda l: None), 0)
        self.assertEqual(fake.asked, [("pull", "alpine:3.20")])
        self.assertEqual(registry.main(["load", "-i", "/x/image.tar"], store=fake, out=lambda l: None), 0)   # the upload's words
        with open(self.store.__file__, encoding="utf-8") as f:
            self.assertIn('DOCKER + ["load", "-i", _part_path(upload_id)]', f.read())
        with mock.patch.object(registry, "DEFAULT_ROOT", os.path.join(self.tmp, "oci", "not-yet")), \
                mock.patch.object(self.store.subprocess, "run", side_effect=AssertionError("an engine asked for its folder")):
            self.assertEqual(self.store._upload_storage_paths("docker", None)[-1], self.tmp)    # the store's own folder (or where it will be)


class OnlyItsOwnStore(unittest.TestCase):
    """Part 8: the store lists and removes only its own images; a Docker on the host is never asked."""
    def test_listed_and_removed_from_its_own_store_only(self):
        store, core = load_store()
        core.jobs, core.need_admin = {}, (lambda u: None)
        core.LABS = tempfile.mkdtemp(prefix="dec-a-labs-")
        self.addCleanup(shutil.rmtree, core.LABS, True)
        kept = ["alpine:3.20"]
        core.subprocess = types.SimpleNamespace(run=through(store, Recorder(kept)))
        with mock.patch.object(store.shutil, "which", lambda name: "/usr/bin/docker"):
            self.assertEqual(store.docker_present(fresh=True), {"alpine:3.20"})
            store.docker_remove(types.SimpleNamespace(user={}, body={"image": "alpine:3.20"}))
            self.assertEqual(kept, [])
            self.assertEqual(store.docker_present(), set())


if __name__ == "__main__":
    unittest.main()

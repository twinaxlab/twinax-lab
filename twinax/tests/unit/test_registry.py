"""Container images without a container engine (registry.py, EVE removal lane L5): the registry's protocol against a
stand-in registry, every download checked, the layers put together as an engine's export gives them, the `docker` words
the store uses, and ctrimage.ensure taking an image from this store with no engine asked."""
import gzip, hashlib, http.server, io, json, os, shutil, sys, tarfile, tempfile, threading, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import ctrimage, registry


def sha(b):
    return "sha256:" + hashlib.sha256(b).hexdigest()


def layer(entries, zipped=True, fmt=tarfile.PAX_FORMAT):
    """A layer blob from [(name, kind, value)]: kind file (bytes) | dir | sym (target) | link (target) | wh (a whiteout)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=fmt) as t:
        for name, kind, value in entries:
            m = tarfile.TarInfo(name)
            m.mode, m.uid, m.gid, m.mtime = 0o755 if kind == "dir" else 0o644, 0, 0, 1700000000
            if kind == "dir":
                m.type = tarfile.DIRTYPE
            elif kind == "sym":
                m.type, m.linkname = tarfile.SYMTYPE, value
            elif kind == "link":
                m.type, m.linkname = tarfile.LNKTYPE, value
            if kind in ("file", "wh"):
                data = value or b""
                m.size = len(data)
                t.addfile(m, io.BytesIO(data))
            else:
                t.addfile(m)
    raw = buf.getvalue()
    return gzip.compress(raw, mtime=0) if zipped else raw


def listing(path):
    """{name: (kind, content or link target)} of a tar file."""
    out = {}
    with tarfile.open(path) as t:
        for m in t:
            if m.isreg():
                out[m.name] = ("file", t.extractfile(m).read())
            elif m.isdir():
                out[m.name] = ("dir", None)
            elif m.issym():
                out[m.name] = ("sym", m.linkname)
            elif m.islnk():
                out[m.name] = ("link", m.linkname)
    return out


class Hub:
    """A stand-in registry: token service, manifests (a multi-arch list and each build), blobs. `calls` = what was asked."""
    def __init__(self):
        self.blobs, self.manifests, self.tags, self.calls, self.token, self.broken = {}, {}, {}, [], "t0k", set()

    def image(self, repo, tag, layers, cmd=("/bin/sh",), arch="amd64", listed=True, env=("PATH=/bin",)):
        cfg = json.dumps({"architecture": arch, "os": "linux", "config": {"Cmd": list(cmd), "Env": list(env), "WorkingDir": "/srv", "Entrypoint": None}}).encode()
        for b in [cfg] + layers:
            self.blobs[sha(b)] = b
        man = json.dumps({"schemaVersion": 2, "mediaType": registry.MANIFEST_TYPES[1],
                          "config": {"mediaType": "application/vnd.docker.container.image.v1+json", "size": len(cfg), "digest": sha(cfg)},
                          "layers": [{"mediaType": "application/vnd.docker.image.rootfs.diff.tar.gzip", "size": len(b), "digest": sha(b)} for b in layers]}).encode()
        self.manifests[(repo, sha(man))] = (registry.MANIFEST_TYPES[1], man)
        if listed:                                           # behind a list of builds: this one, another processor's, an attestation
            idx = json.dumps({"schemaVersion": 2, "mediaType": registry.INDEX_TYPES[0], "manifests": [
                {"digest": "sha256:" + "0" * 64, "platform": {"architecture": "s390x", "os": "linux"}},
                {"digest": sha(man), "platform": {"architecture": arch, "os": "linux"}},
                {"digest": "sha256:" + "1" * 64, "platform": {"architecture": "unknown", "os": "unknown"}}]}).encode()
            self.manifests[(repo, sha(idx))] = (registry.INDEX_TYPES[0], idx)
            self.tags[(repo, tag)] = sha(idx)
        else:
            self.tags[(repo, tag)] = sha(man)
        return self.tags[(repo, tag)]                        # the image's id: the digest its name stands for

    def __call__(self, url, headers=None, auth=None, method="GET"):
        self.calls.append(url)
        headers = headers or {}
        if url.startswith("https://auth.example/token"):
            return 200, {}, io.BytesIO(json.dumps({"token": self.token}).encode())
        if url.startswith(registry.SEARCH):
            return 200, {}, io.BytesIO(json.dumps({"results": [
                {"name": "nicolaka/netshoot", "description": "a network toolbox", "star_count": 900, "is_official": False},
                {"name": "alpine", "description": "small", "star_count": 11000, "is_official": True}]}).encode())
        m = __import__("re").fullmatch(r"https://registry-1\.docker\.io/v2/(.+)/(manifests|blobs)/(.+)", url)
        if not m:
            return 404, {}, io.BytesIO(b"")
        if auth != "Bearer " + self.token:
            return 401, {"WWW-Authenticate": 'Bearer realm="https://auth.example/token",service="registry.docker.io",scope="repository:%s:pull"' % m.group(1)}, io.BytesIO(b"")
        repo, what, ref = m.groups()
        if what == "manifests":
            digest = ref if ref.startswith("sha256:") else self.tags.get((repo, ref))
            got = self.manifests.get((repo, digest))
            if not got:
                return 404, {}, io.BytesIO(b"")
            return 200, {"Content-Type": got[0], "Docker-Content-Digest": digest}, io.BytesIO(got[1])
        b = self.blobs.get(ref)
        if b is None:
            return 404, {}, io.BytesIO(b"")
        if ref in self.broken:
            b = b[:-1] + bytes([b[-1] ^ 1])
        rng = headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].rstrip("-"))
            return (416, {}, io.BytesIO(b"")) if start >= len(b) else (206, {}, io.BytesIO(b[start:]))
        return 200, {}, io.BytesIO(b)


BASE = layer([("etc", "dir", None), ("etc/hosts", "file", b"127.0.0.1 localhost\n"), ("bin", "dir", None), ("bin/sh", "file", b"#!shell")])


class Names(unittest.TestCase):
    def test_names_are_dockers(self):
        p = registry.parse
        self.assertEqual(p("alpine"), {"host": "registry-1.docker.io", "repo": "library/alpine", "ref": "latest", "name": "alpine:latest",
                                       "shown": "docker.io/library/alpine:latest"})
        self.assertEqual((p("nicolaka/netshoot:v0.13")["repo"], p("nicolaka/netshoot:v0.13")["name"]), ("nicolaka/netshoot", "nicolaka/netshoot:v0.13"))
        self.assertEqual((p("ghcr.io/x/y:1")["host"], p("ghcr.io/x/y:1")["repo"], p("ghcr.io/x/y:1")["name"]), ("ghcr.io", "x/y", "ghcr.io/x/y:1"))
        self.assertEqual(p("localhost:5000/a")["host"], "localhost:5000")
        self.assertEqual(p("docker.io/library/alpine:3.20")["name"], "alpine:3.20")
        d = "sha256:" + "a" * 64
        self.assertEqual((p(f"alpine@{d}")["ref"], p(f"alpine@{d}")["name"]), (d, f"alpine@{d}"))
        for bad in ("", "UPPER", "a b", "../x", "alpine:", "x@sha256:12", "alpine:t g", "-x"):
            with self.assertRaises(registry.RegistryError):
                p(bad)

    def test_this_machines_processor_as_registries_name_it(self):
        self.assertEqual(registry.platform_of("x86_64"), {"os": "linux", "architecture": "amd64"})
        self.assertEqual(registry.platform_of("aarch64"), {"os": "linux", "architecture": "arm64"})
        self.assertEqual(registry.platform_of("armv7l"), {"os": "linux", "architecture": "arm", "variant": "v7"})


class Pull(unittest.TestCase):
    def setUp(self):
        self.hub, self.root = Hub(), tempfile.mkdtemp()
        self.store = registry.Store(self.root, http=self.hub, machine="x86_64")

    def test_an_image_is_pulled_for_this_processor_checked_and_listed(self):
        cfg = self.hub.image("library/alpine", "3.20", [BASE])
        said = []
        got = self.store.pull("alpine:3.20", said.append)
        self.assertEqual((got["name"], got["id"], got["new"]), ("alpine:3.20", cfg, True))
        self.assertEqual(said[0], "3.20: Pulling from library/alpine")
        self.assertIn(f"{sha(BASE).split(':')[1][:12]}: Pull complete", said)
        self.assertEqual(said[-2:], ["Status: Downloaded newer image for alpine:3.20", "docker.io/library/alpine:3.20"])
        self.assertTrue(any(u.startswith("https://auth.example/token?service=registry.docker.io&scope=repository%3Alibrary%2Falpine%3Apull") for u in self.hub.calls))
        self.assertEqual(self.store.images(), ["alpine:3.20"])
        info = self.store.inspect("alpine:3.20")
        self.assertEqual((info["Id"], info["Config"]["Cmd"], info["Config"]["WorkingDir"]), (cfg, ["/bin/sh"], "/srv"))   # the id an engine gives it
        self.assertEqual(said[-3], f"Digest: {cfg}")
        with open(os.path.join(self.root, "blobs", "sha256", sha(BASE).split(":")[1]), "rb") as f:
            self.assertEqual(f.read(), BASE)
        n, said = len(self.hub.calls), []
        self.assertFalse(self.store.pull("alpine:3.20", said.append)["new"])              # again: nothing is downloaded twice
        self.assertFalse(any("/blobs/" in u for u in self.hub.calls[n:]))
        self.assertIn("Status: Image is up to date for alpine:3.20", said)
        self.assertIsNone(self.store.inspect("alpine:3.19"))
        self.assertEqual(self.store.inspect("docker.io/library/alpine:3.20")["Id"], cfg)       # the same image under its full name

    def files(self):
        return set(os.listdir(os.path.join(self.root, "blobs", "sha256")))

    def test_a_newer_version_and_a_removed_image_leave_no_file_behind(self):
        """Final audit B-27, B-16: the layers only the older version used stayed for good; an image got by its digest and
        then named kept every layer after its removal, under a name no list shows."""
        two, three = layer([("a", "file", b"2")]), layer([("a", "file", b"3")])
        self.hub.image("library/alpine", "latest", [BASE, two])
        self.store.pull("alpine")
        before = self.files()
        self.hub.image("library/alpine", "latest", [BASE, three])
        self.store.pull("alpine")
        now = self.files()
        self.assertNotIn(sha(two).split(":")[1], now)
        self.assertEqual((len(before), len(now)), (3, 3))
        top = self.hub.image("library/frr", "10", [BASE, two])
        self.store.pull(f"frr@{top}")
        self.store.tag(f"frr@{top}", "frr:10")
        self.store.tag("frr:10", "frr:mine")
        self.store.remove("frr:mine")                                        # another name a person sees still stands for it
        self.assertIn(f"frr@{top}", self.store.images())
        self.store.remove("frr:10", keep=[f"docker.io/library/frr@{top}"])       # a device of a lab uses it by its digest
        self.assertIn(f"frr@{top}", self.store.images())
        self.assertIsNotNone(self.store.inspect(f"frr@{top}"))
        self.store.tag(f"frr@{top}", "frr:10")
        self.store.remove("frr:10")
        self.assertEqual((self.store.images(), self.files()), (["alpine:latest"], now))
        self.store.remove("alpine")
        self.assertEqual(self.files(), set())

    def test_an_image_that_does_not_fit_is_refused_before_its_first_byte(self):
        self.hub.image("library/alpine", "latest", [BASE])
        with patch.object(registry.shutil, "disk_usage", lambda p: __import__("types").SimpleNamespace(free=registry.ROOM_KEEP)):
            with self.assertRaisesRegex(registry.RegistryError, "not enough free disk"):
                self.store.pull("alpine")
        self.assertFalse(any("/blobs/" in u for u in self.hub.calls))
        self.store.pull("alpine")
        with patch.object(registry.shutil, "disk_usage", lambda p: __import__("types").SimpleNamespace(free=0)):
            self.store.pull("alpine")                                        # it is all here: nothing to fetch, nothing to refuse

    def test_two_pulls_of_one_layer_download_it_once(self):
        """Audit 12-13, BD3-01: two images sharing a layer, pulled at once, wrote one <blob>.part together."""
        import threading
        digest, gets, second, errors = sha(BASE), [], threading.Event(), []

        class Client:
            def get(self, url, extra=None):
                gets.append(url)
                if len(gets) == 1:
                    second.wait(0.5)                     # the first download waits for a second one, if one comes
                else:
                    second.set()
                return 200, {}, io.BytesIO(BASE)

            def why(self, st, what):
                return f"{st} {what}"

        def one():
            try:
                self.store._fetch(Client(), digest, len(BASE), "a layer")
            except Exception as e:
                errors.append(e)
        ts = [threading.Thread(target=one) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(5)
        self.assertEqual((len(gets), errors), (1, []))
        with open(self.store._blob(digest), "rb") as f:
            self.assertEqual(f.read(), BASE)

    def test_a_table_that_cannot_be_read_is_never_written_over(self):
        """Codex part 3, D17: read as empty, a pull wrote a table of one image over every other name."""
        self.hub.image("library/alpine", "3.20", [BASE])
        self.store.pull("alpine:3.20", lambda s: None)
        with open(self.store.index) as f:
            before = f.read()
        with open(self.store.index, "w") as f:
            f.write(before[:-5])                                         # cut short
        with self.assertRaises(registry.RegistryError):
            self.store.pull("alpine:3.20", lambda s: None)
        with open(self.store.index) as f:
            self.assertEqual(f.read(), before[:-5])                      # left as it was found, for a person to repair

    def test_a_removed_images_files_go_only_after_its_name_and_a_pull_never_publishes_a_missing_file(self):
        """Codex part 3, D21: the files went before the table was written; and a pull could publish a name whose layer a
        removal had just deleted."""
        self.hub.image("library/alpine", "3.20", [BASE])
        self.store.pull("alpine:3.20", lambda s: None)
        blob = os.path.join(self.root, "blobs", "sha256", sha(BASE).split(":")[1])
        from unittest import mock
        with mock.patch.object(registry.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.remove("alpine:3.20")
        self.assertTrue(os.path.exists(blob))                            # the table was not written: nothing deleted
        self.assertEqual(self.store.images(), ["alpine:3.20"])
        entry = json.load(open(self.store.index))["alpine:3.20"]
        os.remove(blob)                                                  # gone between a pull's check and its publication
        with self.assertRaises(registry.RegistryError):
            self.store._change(lambda t: (self.store._whole(entry, "alpine:3.20"), t.__setitem__("alpine:3.20", entry)))

    def test_a_download_that_did_not_arrive_whole_is_never_kept(self):
        self.hub.image("library/alpine", "3.20", [BASE])
        self.hub.broken.add(sha(BASE))
        with self.assertRaises(registry.RegistryError) as e:
            self.store.pull("alpine:3.20")
        self.assertIn("did not arrive whole", str(e.exception))
        kept = os.listdir(os.path.join(self.root, "blobs", "sha256"))        # (its description, a few lines, came first and whole)
        self.assertEqual((self.store.images(), [n for n in kept if n.startswith(sha(BASE)[7:])], len(kept)), ([], [], 1))
        self.hub.broken.clear()
        self.assertTrue(self.store.pull("alpine:3.20")["new"])

    def test_a_download_cut_short_goes_on_from_where_it_was(self):
        self.hub.image("library/alpine", "3.20", [BASE])
        d = os.path.join(self.root, "blobs", "sha256")
        os.makedirs(d)
        with open(os.path.join(d, sha(BASE).split(":")[1] + ".part"), "wb") as f:
            f.write(BASE[:20])
        seen = []
        real = self.hub.__call__
        self.store.http = lambda url, headers=None, auth=None, method="GET": (seen.append((headers or {}).get("Range")), real(url, headers, auth, method))[1]
        self.store.pull("alpine:3.20")
        self.assertIn("bytes=20-", seen)
        with open(os.path.join(d, sha(BASE).split(":")[1]), "rb") as f:
            self.assertEqual(f.read(), BASE)
        self.store.remove("alpine:3.20")
        with open(os.path.join(d, sha(BASE).split(":")[1] + ".part"), "wb") as f:      # a copy that was whole but never put in place
            f.write(BASE)
        self.assertTrue(self.store.pull("alpine:3.20")["new"])

    def test_refusals_say_why(self):
        self.hub.image("library/alpine", "3.20", [BASE], arch="arm64")
        with self.assertRaises(registry.RegistryError) as e:
            self.store.pull("alpine:3.20")
        self.assertIn("no build for this server's processor (amd64); it has: linux/arm64, linux/s390x", str(e.exception))
        with self.assertRaises(registry.RegistryError) as e:
            self.store.pull("nothere:1")
        self.assertIn("is not there (or is private)", str(e.exception))
        def down(*a, **k):
            raise registry.RegistryError("the registry did not answer (timed out): is this server on the internet?")
        with self.assertRaises(registry.RegistryError) as e:
            registry.Store(self.root, http=down).pull("alpine")
        self.assertIn("on the internet", str(e.exception))
        self.assertEqual(registry.Store(self.root, http=self.hub, machine="aarch64").pull("alpine:3.20")["name"], "alpine:3.20")

    def test_removing_a_name_keeps_what_another_name_still_uses(self):
        self.hub.image("library/alpine", "3.20", [BASE])
        top = layer([("opt/tool", "file", b"t")])
        self.hub.image("x/tool", "1", [BASE, top], listed=False)
        self.store.pull("alpine:3.20"); self.store.pull("x/tool:1")
        blobs = lambda: set(os.listdir(os.path.join(self.root, "blobs", "sha256")))
        self.assertTrue(self.store.remove("x/tool:1"))
        self.assertIn(sha(BASE).split(":")[1], blobs())                              # alpine still stands on it
        self.assertNotIn(sha(top).split(":")[1], blobs())
        self.assertFalse(self.store.remove("x/tool:1"))
        self.assertTrue(self.store.remove("alpine"[:6] + ":3.20"))
        self.assertEqual((blobs(), self.store.images()), (set(), []))

    def test_the_token_is_never_sent_on_to_the_storage_a_registry_redirects_to(self):
        seen = {}

        class Storage(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen["storage"] = self.headers.get("Authorization")
                self.send_response(200); self.send_header("Content-Length", "4"); self.end_headers(); self.wfile.write(b"blob")

            def log_message(self, *a):
                pass

        storage = http.server.HTTPServer(("127.0.0.1", 0), Storage)

        class Front(Storage):
            def do_GET(self):
                seen["registry"] = self.headers.get("Authorization")
                self.send_response(307); self.send_header("Location", f"http://127.0.0.1:{storage.server_port}/x"); self.end_headers()

        front = http.server.HTTPServer(("127.0.0.1", 0), Front)
        for s in (storage, front):
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.addCleanup(s.server_close); self.addCleanup(s.shutdown)
        st, _, body = registry._http(f"http://127.0.0.1:{front.server_port}/v2/x/blobs/y", auth="Bearer secret")
        with body:
            self.assertEqual((st, body.read()), (200, b"blob"))
        self.assertEqual(seen, {"registry": "Bearer secret", "storage": None})

    def test_a_token_is_asked_only_of_an_https_realm(self):
        """Review of L5, item 7: any realm a registry named was asked (http, file, another scheme)."""
        asked = []
        def http(url, headers=None, auth=None):
            asked.append(url)
            return 200, {}, io.BytesIO(b'{"token": "t"}')
        hub = registry.Client("registry-1.docker.io", "library/alpine", http=http)
        for realm in ("http://auth.example/token", "file:///etc/passwd", "ftp://auth.example/t", "//auth.example/t"):
            with self.assertRaises(registry.RegistryError):
                hub._token(f'Bearer realm="{realm}",service="x"')
        self.assertEqual(asked, [])
        self.assertEqual(hub._token('Bearer realm="https://auth.example/token",service="x"'), "Bearer t")
        local = registry.Client("localhost:5000", "lab/img", http=http)        # a registry on this machine may say http
        self.assertEqual(local._token('Bearer realm="http://localhost:5000/token"'), "Bearer t")
        with self.assertRaises(registry.RegistryError):
            local._token('Bearer realm="file:///etc/passwd"')


class Flatten(unittest.TestCase):
    """The layers put together: what an engine's export of a new container holds."""
    def export(self, layers):
        d = tempfile.mkdtemp()
        paths = []
        for i, b in enumerate(layers):
            paths.append(os.path.join(d, f"l{i}"))
            with open(paths[-1], "wb") as f:
                f.write(b)
        out = os.path.join(d, "out.tar")
        with tarfile.open(out, "w", format=tarfile.PAX_FORMAT) as t:
            seen = registry.flatten(paths, t, drop=registry.ENGINE_OWN)
            registry.add_engine_files(t, seen, now=5)
        return listing(out)

    def test_later_layers_replace_delete_and_empty(self):
        long = "usr/share/" + "d" * 120 + "/file"                                   # a name long enough for an extended header
        l1 = layer([("./etc", "dir", None), ("./etc/a", "file", b"v1"), ("./etc/b", "file", b"b"), ("d", "dir", None), ("d/x", "file", b"x"),
                    ("d/sub", "dir", None), ("d/sub/y", "file", b"y"), ("f", "file", b"file"), ("e", "dir", None), ("e/z", "file", b"z"),
                    ("s", "sym", "f"), ("opt", "dir", None), ("opt/app", "dir", None), ("opt/app/old", "file", b"o"), (long, "file", b"long"),
                    ("keep", "file", b"k")])
        l2 = layer([("etc/a", "file", b"v2"), ("etc/.wh.b", "wh", None), ("d", "dir", None), ("d/.wh..wh..opq", "wh", None), ("d/new", "file", b"n"),
                    ("f", "dir", None), ("f/inner", "file", b"i"), ("e", "file", b"now a file")])
        l3 = layer([("opt/.wh.app", "wh", None), ("etc/c", "file", b"c")], zipped=False)
        got = self.export([l1, l2, l3])
        self.assertEqual(got["etc/a"], ("file", b"v2"))
        self.assertNotIn("etc/b", got)                                               # deleted by a whiteout
        self.assertEqual((got["d/new"], "d/x" in got, "d/sub" in got, "d/sub/y" in got), (("file", b"n"), False, False, False))   # emptied, then filled
        self.assertEqual((got["f"], got["f/inner"]), (("dir", None), ("file", b"i")))     # a file turned into a folder
        self.assertEqual((got["e"], "e/z" in got), (("file", b"now a file"), False))      # a folder turned into a file
        self.assertEqual((got["opt"], "opt/app" in got, "opt/app/old" in got), (("dir", None), False, False))
        self.assertEqual((got["s"], got["keep"], got["etc/c"], got[long]), (("sym", "f"), ("file", b"k"), ("file", b"c"), ("file", b"long")))
        self.assertFalse(any(".wh." in n or n.startswith(("./", "/")) for n in got))

    def test_hard_links_keep_their_bytes_whatever_a_later_layer_does_to_the_target(self):
        l1 = layer([("bin", "dir", None), ("bin/busybox", "file", b"old"), ("bin/ls", "link", "bin/busybox"), ("bin/cat", "link", "bin/ls"),
                    ("lib/a", "file", b"a"), ("lib/b", "link", "lib/a")])
        l2 = layer([("bin/busybox", "file", b"new"), ("bin/top", "link", "bin/busybox"), ("lib/c", "link", "lib/a")])
        got = self.export([l1, l2])
        self.assertEqual((got["bin/busybox"], got["bin/top"]), (("file", b"new"), ("link", "bin/busybox")))
        self.assertEqual((got["bin/ls"], got["bin/cat"]), (("file", b"old"), ("file", b"old")))    # one file with the old bytes each: never the new ones
        self.assertEqual((got["lib/a"], got["lib/b"]), (("file", b"a"), ("link", "lib/a")))
        self.assertEqual(got["lib/c"], ("link", "lib/a"))                            # a link to a lower layer's file: written after it
        with tempfile.TemporaryDirectory() as d:                                     # and the archive unpacks: every link after its target
            out = os.path.join(d, "o.tar")
            paths = []
            for i, b in enumerate([l1, l2]):
                paths.append(os.path.join(d, f"l{i}"))
                with open(paths[-1], "wb") as f:
                    f.write(b)
            with tarfile.open(out, "w", format=tarfile.PAX_FORMAT) as t:
                registry.flatten(paths, t)
            with tarfile.open(out) as t:
                names = t.getnames()
            self.assertLess(names.index("lib/a"), names.index("lib/c"))
            self.assertLess(names.index("bin/busybox"), names.index("bin/top"))

    def test_any_stack_of_layers_gives_what_applying_them_one_by_one_gives(self):
        """The same answer as the plain way (each layer applied in order to a table of paths), for 300 stacks of layers made
        at random from files, folders, links, deletions and emptied folders over a small tree of names."""
        import random
        rnd = random.Random(20261205)
        names = ["a", "b", "c", "a/x", "a/y", "a/x/p", "a/x/q", "b/x", "b/y", "b/x/p", "c/x", "a/y/p"]
        for case in range(300):
            layers, model = [], {}
            for depth in range(rnd.randint(1, 5)):
                entries, kinds, files = [], {}, []                               # this layer: path -> kind; its plain files (link targets)
                for name in rnd.sample(names, rnd.randint(1, len(names))):
                    parts = name.split("/")
                    if any(kinds.get("/".join(parts[:i])) not in (None, "dir") for i in range(1, len(parts))) or name in kinds:
                        continue                                                 # under something this layer made a file: not a path
                    for i in range(1, len(parts)):                               # a layer names a new path's folders first
                        up = "/".join(parts[:i])
                        if up not in kinds:
                            kinds[up] = "dir"
                            entries.append((up, "dir", None))
                    kind = rnd.choice(["file", "file", "dir", "sym", "link", "wh"])
                    if kind == "link" and not files:
                        kind = "file"
                    if kind == "wh":
                        if any(k.startswith(name + "/") for k in kinds):
                            continue
                        folder, _, base = name.rpartition("/")
                        entries.append(((folder + "/" if folder else "") + ".wh." + base, "wh", None))
                        kinds[name] = "wh"
                        continue
                    value = {"file": f"{case}.{depth}.{name}".encode(), "dir": None, "sym": "a", "link": rnd.choice(files) if files else None}[kind]
                    entries.append((name, kind, value))
                    kinds[name] = kind
                    if kind == "file":
                        files.append(name)
                    if kind == "dir" and rnd.random() < 0.25:
                        entries.append((name + "/.wh..wh..opq", "wh", None))
                        kinds[name] = "opq"
                layers.append(layer(entries, zipped=bool(depth % 2)))
                # ---- the plain way: this layer's deletions against what was there, then its entries
                under = lambda p: [k for k in model if k == p or k.startswith(p + "/")]
                for name, kind in kinds.items():
                    if kind == "wh":
                        for k in under(name):
                            del model[k]
                    elif kind == "opq":
                        for k in under(name):
                            if k != name:
                                del model[k]
                content = {n: v for n, k, v in entries if k == "file"}
                for name, kind, value in entries:
                    if kind == "wh":
                        continue
                    if kind != "dir" or model.get(name, ("dir",))[0] != "dir":   # a folder over a folder keeps what is in it
                        for k in under(name):
                            del model[k]
                    model[name] = ("file", content[value]) if kind == "link" else (kind, value)
            got = self.export(layers)
            got = {n: (("file", got[v[1]][1]) if v[0] == "link" else v) for n, v in got.items()
                   if n not in registry.ENGINE_OWN and n not in ("dev", "dev/pts", "dev/shm", "proc", "sys", "etc")}
            self.assertEqual(got, model, f"case {case}")

    def test_what_an_engine_gives_every_new_container_is_there(self):
        got = self.export([BASE])
        self.assertEqual((got["etc/hosts"], got["bin/sh"]), (("file", b""), ("file", b"#!shell")))    # an engine's export has its own empty one
        for name, kind in ((".dockerenv", "file"), ("dev", "dir"), ("dev/console", "file"), ("dev/pts", "dir"), ("dev/shm", "dir"),
                           ("proc", "dir"), ("sys", "dir"), ("etc/hostname", "file"), ("etc/resolv.conf", "file")):
            self.assertEqual(got[name][0], kind, name)
        self.assertEqual(got["etc/mtab"], ("sym", "/proc/mounts"))
        self.assertEqual(self.export([layer([("app", "file", b"x")])])["etc"], ("dir", None))      # an image with no /etc at all

    def test_a_path_that_would_leave_the_image_is_never_written(self):
        got = self.export([layer([("../evil", "file", b"x"), ("a/../../evil2", "file", b"x"), ("/abs", "file", b"ok"), ("ok", "file", b"ok")])])
        self.assertEqual((got.get("abs"), got.get("ok")), (("file", b"ok"), ("file", b"ok")))
        self.assertFalse(any("evil" in n for n in got))


class Words(unittest.TestCase):
    """The `docker` words the store uses, with the same output."""
    def setUp(self):
        self.hub, self.root, self.out = Hub(), tempfile.mkdtemp(), []
        self.store = registry.Store(self.root, http=self.hub, machine="x86_64")
        self.hub.image("library/alpine", "3.20", [BASE])

    def run_cmd(self, *argv):
        self.out.clear()
        return registry.main(list(argv), self.store, self.out.append)

    def test_pull_images_rmi(self):
        self.assertEqual(self.run_cmd("-H", "tcp://127.0.0.1:4243", "pull", "alpine:3.20"), 0)
        self.assertEqual(self.out[-1], "docker.io/library/alpine:3.20")
        self.run_cmd("images", "--format", "{{.Repository}}:{{.Tag}}")
        self.assertEqual(self.out, ["alpine:3.20"])
        self.run_cmd("images", "--format", "{{.Repository}}")
        self.assertEqual(self.out, ["alpine"])
        self.assertEqual((self.run_cmd("rmi", "alpine:3.20"), self.out), (0, ["Untagged: alpine:3.20"]))
        with patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(self.run_cmd("rmi", "alpine:3.20"), 1)
            self.assertIn("No such image", err.getvalue())
            self.assertEqual(self.run_cmd("pull", "nothere:9"), 1)
            self.assertEqual(self.run_cmd("frobnicate"), 2)

    def test_search_is_docker_hubs_own_in_the_shape_the_store_reads(self):
        self.assertEqual(self.run_cmd("search", "--limit", "24", "--format", "{{json .}}", "netshoot"), 0)
        rows = [json.loads(l) for l in self.out]
        self.assertEqual(rows[0], {"Name": "nicolaka/netshoot", "Description": "a network toolbox", "StarCount": "900", "IsOfficial": "", "IsAutomated": ""})
        self.assertEqual((rows[1]["Name"], rows[1]["IsOfficial"]), ("alpine", "[OK]"))
        self.assertTrue(any(u.startswith(registry.SEARCH + "?q=netshoot&n=24") for u in self.hub.calls))

    def test_an_image_saved_to_a_file_is_loaded_under_its_name_with_the_id_an_engine_gives_it(self):
        cfg = json.dumps({"architecture": "amd64", "os": "linux", "config": {"Cmd": ["/app"], "Env": []}}).encode()
        l1 = layer([("app", "file", b"binary")], zipped=False)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            for name, data in (("abc/layer.tar", l1), ("cfg.json", cfg),
                               ("manifest.json", json.dumps([{"Config": "cfg.json", "RepoTags": ["my/app:1"], "Layers": ["abc/layer.tar", "dup/layer.tar"]}]).encode())):
                m = tarfile.TarInfo(name); m.size = len(data)
                t.addfile(m, io.BytesIO(data))
            m = tarfile.TarInfo("dup/layer.tar"); m.type, m.linkname = tarfile.SYMTYPE, "../abc/layer.tar"     # an older `docker save` names a repeated layer so
            t.addfile(m)
        tar = os.path.join(self.root, "saved.tar")
        with open(tar, "wb") as f:
            f.write(buf.getvalue())
        self.assertEqual((self.run_cmd("load", "-i", tar), self.out), (0, ["Loaded image: my/app:1"]))
        self.assertEqual(self.store.inspect("my/app:1")["Id"], sha(cfg))
        out = os.path.join(self.root, "o.tar")
        self.store.export("my/app:1", out)
        self.assertEqual(listing(out)["app"], ("file", b"binary"))
        self.assertFalse([n for n in os.listdir(self.root) if n.startswith(".load-")])
        with open(tar, "wb") as f:
            f.write(b"not a tar")
        with patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(self.run_cmd("load", "-i", tar), 1)
            self.assertIn("not a saved container image", err.getvalue())


class Ensure(unittest.TestCase):
    """ctrimage.ensure: an image in twinax lab's own store is put together from its files; the engine is never asked."""
    def setUp(self):
        self.hub, self.data = Hub(), tempfile.mkdtemp()
        self.root = os.path.join(self.data, "ctr")
        self.store = registry.Store(os.path.join(self.data, "oci"), http=self.hub, machine="x86_64")
        self.engine = []

    def api(self, method, path, body=None, out=None):
        self.engine.append(path)
        return (200, {}) if path == "/info" else (0, "Connection refused")

    def test_a_start_reads_the_store_the_settings_chose(self):
        """Audit 12-08, M93: the image list and backups read TWINAX_OCI_ROOT; a start looked beside its export folder."""
        from unittest.mock import patch
        with patch.dict(os.environ, {"TWINAX_OCI_ROOT": "/elsewhere/oci"}), patch.object(ctrimage.registry, "DEFAULT_ROOT", "/elsewhere/oci"):
            self.assertEqual(ctrimage.own_store(self.root).root, "/elsewhere/oci")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TWINAX_OCI_ROOT", None)
            self.assertEqual(ctrimage.own_store(self.root).root, self.store.root)

    def test_the_same_key_command_and_files_with_no_engine(self):
        cfg = self.hub.image("library/alpine", "3.20", [BASE, layer([("etc/motd", "file", b"hi")])], cmd=("/bin/sh", "-l"))
        self.store.pull("alpine:3.20")
        self.assertEqual(ctrimage.own_store(self.root).root, self.store.root)        # the store beside the exported images
        clock = [100.0]
        got = ctrimage.ensure("alpine:3.20", self.root, self.api, now=lambda: clock[0])
        ver = cfg.split(":")[1][:12]
        self.assertEqual({k: got[k] for k in ("key", "cmd", "env", "cwd")},
                         {"key": f"alpine_3.20-{ver}", "cmd": ["/bin/sh", "-l"], "env": ["PATH=/bin"], "cwd": "/srv"})
        tar = os.path.join(self.root, got["key"], "rootfs.tar")
        self.assertEqual(got["files"], [{"file": "rootfs.tar", "size": os.path.getsize(tar)}])
        files = listing(tar)
        self.assertEqual((files["bin/sh"], files["etc/motd"], files["proc"]), (("file", b"#!shell"), ("file", b"hi"), ("dir", None)))
        self.assertEqual([p for p in self.engine if p != "/info"], [])               # the engine was never asked for it
        clock[0] += 100 * ctrimage.FRESH_S
        mtime = os.path.getmtime(tar)
        self.assertEqual(ctrimage.ensure("alpine:3.20", self.root, self.api, now=lambda: clock[0]), got)       # unchanged names: the same answer, nothing made again
        self.assertEqual(os.path.getmtime(tar), mtime)
        new = self.hub.image("library/alpine", "3.20", [BASE], cmd=("/bin/ash",))    # the tag now means another image
        self.store.pull("alpine:3.20")
        again = ctrimage.ensure("alpine:3.20", self.root, self.api, now=lambda: clock[0])
        self.assertEqual((again["key"], again["cmd"]), (f"alpine_3.20-{new.split(':')[1][:12]}", ["/bin/ash"]))
        self.assertEqual(os.listdir(self.root), [again["key"]])

    def test_an_image_nowhere_on_a_server_without_an_engine_is_said_as_that(self):
        with patch.object(ctrimage, "engine_here", lambda: False):
            with self.assertRaises(ctrimage.ImageError) as e:
                ctrimage.ensure("nothere:1", self.root, self.api)
        self.assertIn("image nothere:1 is not on this server", str(e.exception))
        with patch.object(ctrimage, "engine_here", lambda: True):                    # EVE's engine is installed and down: said as that
            with self.assertRaises(ctrimage.ImageError) as e:
                ctrimage.ensure("nothere:1", self.root, self.api)
        self.assertIn("did not answer", str(e.exception))

    def test_an_image_only_the_engine_has_is_still_taken_from_it(self):
        def api(method, path, body=None, out=None):
            self.engine.append(path)
            if path.startswith("/images/"):
                return 200, {"Id": "sha256:aaa111222333444555", "Config": {"Cmd": ["/bin/sh"]}}
            if path == "/containers/create":
                return 201, {"Id": "c0ffee"}
            if path.endswith("/export"):
                with open(out, "w") as f:
                    f.write("files")
                return 200, ""
            return 200, {}
        got = ctrimage.ensure("old:1", self.root, api)
        self.assertEqual(got["key"], "old_1-aaa111222333")
        self.assertIn("/containers/c0ffee/export", self.engine)


if __name__ == "__main__":
    unittest.main()


class LoopbackOnly(unittest.TestCase):
    """http only for a registry really on this machine (re-check 12-05: a name that merely starts with "localhost")."""

    def test_loopback_names(self):
        import registry
        for h, want in (("localhost", True), ("localhost:5000", True), ("127.0.0.1:5000", True), ("[::1]:5000", True),
                        ("localhost.example.com", False), ("127.evil.example", False), ("registry-1.docker.io", False)):
            self.assertEqual(registry._loopback(h), want, h)
            self.assertEqual(registry.Client(h, "x/y").base.startswith("http://"), want, h)


class Logins(unittest.TestCase):
    """Audit 12-13, BD3-05: images were pulled anonymously only; a private registry's (or a rate-limited account's) could
    not be pulled, where the old platform's Docker used its own sign-ins."""

    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.path = os.path.join(self.t, "registry-logins.json")

    def tearDown(self):
        shutil.rmtree(self.t, ignore_errors=True)

    def test_kept_root_only_shown_without_the_password_and_forgotten(self):
        self.assertEqual(registry.set_login("docker.io", "ann", "s3cret", self.path), registry.HUB_HOST)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(registry.logins_shown(self.path), [{"host": registry.HUB_HOST, "user": "ann"}])
        self.assertNotIn("s3cret", json.dumps(registry.logins_shown(self.path)))
        for bad in (("bad host!", "u", "p"), ("ghcr.io", "a:b", "p"), ("ghcr.io", "u", "two\nlines")):
            with self.assertRaises(registry.RegistryError):
                registry.set_login(*bad, path=self.path)
        registry.set_login("hub.docker.com", None, None, self.path)
        self.assertEqual(registry.logins(self.path), {})

    def test_two_sign_ins_saved_at_once_are_both_kept(self):
        """Lead's pass: two admins saving at the same moment each read the file, then wrote it: one sign-in was lost."""
        real, other = registry.logins, []

        def read_then_the_other_saves(path=None):
            d = real(path)
            if not other:                                    # the second admin's save, while the first one holds what it read
                other.append(threading.Thread(target=registry.set_login, args=("b.example", "bob", "p2", self.path)))
                other[0].start()
                other[0].join(0.5)
            return d
        with patch.object(registry, "logins", read_then_the_other_saves):
            registry.set_login("a.example", "ann", "p1", self.path)
            other[0].join(5)
        self.assertEqual(sorted(registry.logins(self.path)), ["a.example", "b.example"])

    def test_the_token_is_asked_with_the_kept_sign_in_and_basic_registries_take_it(self):
        import base64
        seen = []

        def http(url, headers=None, auth=None):
            seen.append((url, auth))
            if url.startswith("https://auth.example/token"):
                ok = auth == "Basic " + base64.b64encode(b"ann:s3cret").decode()
                return (200 if ok else 401), {}, io.BytesIO(json.dumps({"token": "T"} if ok else {}).encode())
            return 401, {}, io.BytesIO(b"")
        c = registry.Client("ghcr.io", "me/priv", http, login={"user": "ann", "password": "s3cret"})
        self.assertEqual(c._token('Bearer realm="https://auth.example/token",service="ghcr.io"'), "Bearer T")
        self.assertEqual(c._token('Basic realm="r"'), "Basic " + base64.b64encode(b"ann:s3cret").decode())
        anon = registry.Client("ghcr.io", "me/priv", http)
        with self.assertRaisesRegex(registry.RegistryError, "Registry sign-in"):
            anon._token('Basic realm="r"')
        with self.assertRaisesRegex(registry.RegistryError, "gave no access token"):
            anon._token('Bearer realm="https://auth.example/token"')
        bad = registry.Client("ghcr.io", "me/priv", http, login={"user": "ann", "password": "wrong"})
        with self.assertRaisesRegex(registry.RegistryError, "refused the kept sign-in of ann"):
            bad._token('Bearer realm="https://auth.example/token"')

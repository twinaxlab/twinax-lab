import hashlib, http.client, io, json, os, sys, tempfile, threading, unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import cluster, images

DATA = os.urandom(300_000)
SHA = hashlib.sha256(DATA).hexdigest()


class Stream(io.BytesIO):
    def __init__(self, data, on_read=None):
        super().__init__(data)
        self.on_read = on_read

    def read(self, n=-1):
        if self.on_read:
            self.on_read()
        return super().read(n)


class Fetch:
    """A fake master: serves DATA for any request, counts calls, can lie about sha/size/content."""

    def __init__(self, data=DATA, sha=None, size=None, on_read=None):
        self.data, self.sha, self.size, self.on_read, self.calls = data, sha, size, on_read, []

    def __call__(self, kind, image, name):
        self.calls.append((kind, image, name))
        return (self.sha or hashlib.sha256(self.data).hexdigest(), self.size if self.size is not None else len(self.data),
                Stream(self.data, self.on_read))


def ident(p):
    """The file id the master sends with its own path (X-Local-Id): which file its checksum is of."""
    st = os.stat(p)
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"


def root_files(root):
    return sorted(os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root) for f in fs)


class Cache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "images")
        self.fetch = Fetch()
        self.cache = images.Cache(self.root, self.fetch, free=lambda p: 10**12, chunk=64 * 1024)

    def tearDown(self):
        self.tmp.cleanup()

    def ensure(self, files=None, kind="qemu", image="viosl2-15.2"):
        return self.cache.ensure(kind, image, files or [{"file": "virtioa.qcow2", "size": len(DATA)}])

    def test_downloads_once_verifies_and_returns_the_local_path(self):
        paths = self.ensure()
        want = os.path.join(self.root, "qemu", "viosl2-15.2", "virtioa.qcow2")
        self.assertEqual(paths, {"virtioa.qcow2": want})
        self.assertEqual(open(want, "rb").read(), DATA)
        self.assertEqual(root_files(self.root), ["qemu/viosl2-15.2/virtioa.qcow2", "qemu/viosl2-15.2/virtioa.qcow2.sha256"])   # no .part left
        self.ensure()                                                       # second start: cached, nothing fetched
        self.assertEqual(len(self.fetch.calls), 1)

    def test_the_masters_own_file_is_linked_not_copied_a_second_time(self):
        """Audit 12-08, M11: on the main server every image was copied a second time onto the same disk, and a start was
        refused when that copy did not fit. The master names its file to its own agent: linked, no free space needed."""
        src = os.path.join(self.tmp.name, "store-virtioa.qcow2")
        with open(src, "wb") as f:
            f.write(DATA)
        fetch = Fetch()
        real = fetch.__call__
        def linked(kind, image, name):
            sha, n, body = real(kind, image, name)
            body.local, body.local_id = src, ident(src)
            return sha, n, body
        self.cache = images.Cache(self.root, linked, free=lambda p: 0, chunk=64 * 1024, local=True)   # no room for a copy
        path = self.ensure()["virtioa.qcow2"]
        self.assertTrue(os.path.samefile(path, src))
        self.ensure()                                                       # trusted as any copy: not fetched again
        self.assertEqual(len(fetch.calls), 1)
        def gone(kind, image, name):                                        # a file it cannot link: copied as from any master
            sha, n, body = real(kind, image, name)
            body.local = os.path.join(self.tmp.name, "not-here")
            return sha, n, body
        self.cache = images.Cache(self.root, gone, free=lambda p: 10**12, chunk=64 * 1024, local=True)
        p2 = self.cache.ensure("qemu", "other", [{"file": "virtioa.qcow2", "size": len(DATA)}])["virtioa.qcow2"]
        self.assertFalse(os.path.samefile(p2, src))
        self.assertEqual(open(p2, "rb").read(), DATA)

    def test_a_file_replaced_after_its_checksum_is_copied_never_linked(self):
        """Final review 12-09, C9: the link was checked by size only; a same-size replacement (raw images are fixed size)
        between the checksum and the link was recorded under the old digest."""
        src = os.path.join(self.tmp.name, "store-virtioa.qcow2")
        with open(src, "wb") as f:
            f.write(DATA)
        was = ident(src)                                                    # what the master hashed
        os.replace(src, src + ".old")
        with open(src, "wb") as f:
            f.write(os.urandom(len(DATA)))                                  # a same-size file put in its place since
        def fetch(kind, image, name):
            body = Stream(DATA); body.local, body.local_id = src, was
            return hashlib.sha256(DATA).hexdigest(), len(DATA), body
        self.cache = images.Cache(self.root, fetch, free=lambda p: 10**12, chunk=64 * 1024, local=True)
        path = self.ensure()["virtioa.qcow2"]
        self.assertFalse(os.path.samefile(path, src))
        self.assertEqual(open(path, "rb").read(), DATA)

    def test_a_copy_made_before_the_link_becomes_one_once(self):
        """M11 on an upgrade (test master 12-09): the server's own agent kept the second copy it made before 0.8.x, since a
        trusted copy is never fetched again. A copy with a link count of 1 is swapped for a link when the master's file
        has the same sha and size; when it cannot be linked the copy stays, and the master is not asked again."""
        self.ensure()                                                       # the old agent's own copy
        path = os.path.join(self.root, "qemu", "viosl2-15.2", "virtioa.qcow2")
        src = os.path.join(self.tmp.name, "store-virtioa.qcow2")
        with open(src, "wb") as f:
            f.write(DATA)
        calls = []
        def serve(local, data=DATA):
            def fetch(kind, image, name):
                calls.append(name)
                body = Stream(data); body.local = local
                body.local_id = ident(local) if os.path.exists(local) else ""
                return hashlib.sha256(data).hexdigest(), len(data), body
            return fetch
        for local, data in ((src, os.urandom(len(DATA))), (os.path.join(self.tmp.name, "not-here"), DATA)):
            self.cache = images.Cache(self.root, serve(local, data), free=lambda p: 10**12, local=True)
            calls.clear()
            self.ensure(); self.ensure()                                    # other bytes, or no file to link: the copy stays
            self.assertEqual((calls, os.path.samefile(path, src), open(path, "rb").read()), (["virtioa.qcow2"], False, DATA))
        self.cache = images.Cache(self.root, serve(src), free=lambda p: 10**12, local=True)
        calls.clear()
        self.assertEqual(self.ensure(), {"virtioa.qcow2": path})
        self.assertTrue(os.path.samefile(path, src))
        self.assertTrue(self.cache._trusted(path, len(DATA)))
        self.ensure()
        self.assertEqual(calls, ["virtioa.qcow2"])                          # linked now: never asked again
        self.assertEqual(root_files(self.root), ["qemu/viosl2-15.2/virtioa.qcow2", "qemu/viosl2-15.2/virtioa.qcow2.sha256"])

    def test_path_traversal_refused(self):
        for kind, image, name in [("qemu", "../etc", "x"), ("qemu", "a/b", "x"), ("qemu", "ok", "../../etc/passwd"), ("qemu", "ok", "a/b"),
                                  ("qemu", "ok", ".hidden"), ("qemu", "ok", ""), ("../x", "ok", "f"), ("docker", "ok", "f"), ("qemu", "..", "f")]:
            with self.assertRaises(images.ImageError, msg=(kind, image, name)):
                self.cache.ensure(kind, image, [{"file": name, "size": 1}])
        self.assertEqual(self.fetch.calls, [])                              # refused before any request
        self.assertFalse(os.path.exists(self.root) and root_files(self.root))

    def test_checksum_mismatch_deletes_and_errors(self):
        self.cache.fetch = Fetch(sha="0" * 64)
        with self.assertRaises(images.ImageError) as e:
            self.ensure()
        self.assertIn("checksum", str(e.exception))
        self.assertEqual(root_files(self.root), [])                         # nothing to boot
        self.assertEqual(self.cache.progress()["qemu/viosl2-15.2"]["state"], "failed")

    def test_corrupt_bytes_with_the_servers_sha_are_caught(self):
        bad = bytearray(DATA); bad[100] ^= 1
        self.cache.fetch = Fetch(data=bytes(bad), sha=SHA)                  # the master's hash is of the good file
        with self.assertRaises(images.ImageError):
            self.ensure()
        self.assertEqual(root_files(self.root), [])

    def test_short_download_is_an_error(self):
        self.cache.fetch, self.cache.wait = Fetch(data=DATA[:1000], sha=SHA, size=len(DATA)), lambda fn, got: fn()   # asked once only
        with self.assertRaises(images.ImageError) as e:
            self.ensure()
        self.assertIn("incomplete", str(e.exception))
        self.assertEqual(root_files(self.root), [])

    def test_partial_image_refetched(self):
        d = os.path.join(self.root, "qemu", "viosl2-15.2")
        os.makedirs(d)
        open(os.path.join(d, "virtioa.qcow2.part"), "wb").write(DATA[:5000])    # the agent died half way
        paths = self.ensure()
        self.assertEqual(len(self.fetch.calls), 1)
        self.assertEqual(open(paths["virtioa.qcow2"], "rb").read(), DATA)
        self.assertFalse(os.path.exists(os.path.join(d, "virtioa.qcow2.part")))

    def test_truncated_or_unverified_final_file_is_refetched(self):
        paths = self.ensure()
        p = paths["virtioa.qcow2"]
        with open(p, "r+b") as f:
            f.truncate(1000)                                                # damaged after the fact
        self.ensure()
        self.assertEqual(len(self.fetch.calls), 2)
        self.assertEqual(open(p, "rb").read(), DATA)
        os.remove(p + ".sha256")                                            # a file nobody verified is not trusted
        open(p + ".plain", "w").close()                                     # the launcher's copy of the file it replaces
        self.ensure()
        self.assertEqual(len(self.fetch.calls), 3)
        self.assertFalse(os.path.exists(p + ".plain"))                      # goes with it (audit 12-13, A3-02)

    def test_size_in_the_spec_must_match(self):
        self.ensure()
        with self.assertRaises(images.ImageError):                          # the master's file changed size: the new copy disagrees
            self.cache.ensure("qemu", "viosl2-15.2", [{"file": "virtioa.qcow2", "size": len(DATA) + 1}])

    def test_progress_reported_while_copying(self):
        seen = []
        self.cache.fetch = Fetch(on_read=lambda: seen.append(dict(self.cache.progress().get("qemu/viosl2-15.2") or {})))
        self.ensure()
        copying = [s for s in seen if s.get("state") == "copying"]
        self.assertTrue(copying)
        self.assertEqual(copying[-1]["total"], len(DATA))
        self.assertEqual([s["done"] for s in copying], sorted(s["done"] for s in copying))
        self.assertGreater(copying[-1]["done"], 0)
        last = self.cache.progress()["qemu/viosl2-15.2"]
        self.assertEqual((last["state"], last["done"], last["total"]), ("ready", len(DATA), len(DATA)))

    def test_not_enough_disk_refused_before_downloading(self):
        self.cache.free = lambda p: 1000
        with self.assertRaises(images.ImageError) as e:
            self.ensure()
        self.assertIn("disk", str(e.exception))
        self.assertEqual(self.fetch.calls, [])

    def test_concurrent_ensure_fetches_once(self):
        gate = threading.Event()
        self.cache.fetch = Fetch(on_read=lambda: gate.wait(1))
        out, errs = [], []

        def go():
            try:
                out.append(self.ensure())
            except Exception as e:
                errs.append(e)
        ts = [threading.Thread(target=go) for _ in range(3)]
        [t.start() for t in ts]
        gate.set()
        [t.join(5) for t in ts]
        self.assertEqual((errs, len(out)), ([], 3))
        self.assertEqual(len(self.cache.fetch.calls), 1)

    def test_sweep_removes_stale_part_files_only(self):
        paths = self.ensure()
        d = os.path.dirname(paths["virtioa.qcow2"])
        open(os.path.join(d, "other.qcow2.part"), "wb").write(b"x")
        self.cache.sweep()
        self.assertEqual(root_files(self.root), ["qemu/viosl2-15.2/virtioa.qcow2", "qemu/viosl2-15.2/virtioa.qcow2.sha256"])

    def test_server_error_becomes_an_image_error(self):
        def refuse(*a):
            raise images.ImageError("the master refused: 404 no such image file")
        self.cache.fetch = refuse
        with self.assertRaises(images.ImageError):
            self.ensure()


# ---------------------------------------------------------------- master side
class Master(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addons = os.path.join(self.tmp.name, "addons")
        os.makedirs(os.path.join(self.addons, "qemu", "img-1.0"))
        os.makedirs(os.path.join(self.addons, "qemu", "other"))
        open(os.path.join(self.addons, "qemu", "img-1.0", "hda.qcow2"), "wb").write(DATA)
        open(os.path.join(self.addons, "qemu", "other", "secret.txt"), "wb").write(b"nope")
        open(os.path.join(self.tmp.name, "outside.txt"), "wb").write(b"nope")
        self.ctl = cluster.Controller(os.path.join(self.tmp.name, "cluster"), addons=self.addons)

    def tearDown(self):
        self.tmp.cleanup()

    def test_image_file_confined_to_its_directory(self):
        path, size = self.ctl.image_file("qemu", "img-1.0", "hda.qcow2")
        self.assertEqual((path, size), (os.path.join(self.addons, "qemu", "img-1.0", "hda.qcow2"), len(DATA)))
        for args in [("qemu", "img-1.0", "../other/secret.txt"), ("qemu", "../other", "secret.txt"), ("qemu", "img-1.0", "../../../outside.txt"),
                     ("qemu", "..", "x"), ("qemu", "img-1.0", "/etc/passwd"), ("qemu", "img-1.0", "a/b"), ("qemu", "", "hda.qcow2"),
                     ("iol", "img-1.0", "hda.qcow2"), ("../qemu", "img-1.0", "hda.qcow2"), (None, None, None), ("qemu", "img-1.0", ".x")]:
            with self.assertRaises(ValueError, msg=args):
                self.ctl.image_file(*args)
        with self.assertRaises(FileNotFoundError):
            self.ctl.image_file("qemu", "img-1.0", "missing.qcow2")
        with self.assertRaises(FileNotFoundError):                              # a directory is not an image file
            os.makedirs(os.path.join(self.addons, "qemu", "img-1.0", "sub"))
            self.ctl.image_file("qemu", "img-1.0", "sub")

    def test_sha_is_cached_per_file_version(self):
        p, _ = self.ctl.image_file("qemu", "img-1.0", "hda.qcow2")
        self.assertEqual(self.ctl.image_sha(p), SHA)
        self.ctl._sha[next(iter(self.ctl._sha))] = "cached"
        self.assertEqual(self.ctl.image_sha(p), "cached")                       # not hashed again
        open(p, "ab").write(b"more")                                            # the file changed: new hash
        self.assertNotEqual(self.ctl.image_sha(p), "cached")

    def test_over_tls_with_member_certificate(self):
        """Real sockets: the agent's Fetcher pulls a file, sha256 matches, traversal and a missing certificate are refused."""
        srv = cluster.make_server(self.ctl, "127.0.0.1", 0)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            import clusterstate, pki
            self.ctl.store.upsert(clusterstate.Member(id="sat1", name="sat", addr="127.0.0.1"))
            cert, key = pki.issue(self.ctl.dir, "sat1")
            ad = os.path.join(self.tmp.name, "agent")
            os.makedirs(ad)
            for text, f in ((cert, "cert.pem"), (key, "key.pem"), (open(pki.ensure_ca(self.ctl.dir)[0]).read(), "ca.pem")):
                open(os.path.join(ad, f), "w").write(text)
            json.dump({"m": "127.0.0.1", "p": port}, open(os.path.join(ad, "master.json"), "w"))
            fetch = images.Fetcher(ad)
            json.dump({"m": "127.0.0.9", "p": port, "old": ["127.0.0.1"]}, open(os.path.join(ad, "master.json"), "w"))   # moved on: the
            self.assertEqual(fetch.hosts()[0], ["127.0.0.9", "127.0.0.1"])     # fetcher follows the file and falls back to the old address
            sha, size, body = fetch("qemu", "img-1.0", "hda.qcow2")
            got = body.read(10**7)
            body.close()
            self.assertEqual((sha, size, hashlib.sha256(got).hexdigest()), (SHA, len(DATA), SHA))
            for same, start in ((SHA, 1000), ("0" * 64, 0)):                    # the rest of a cut copy, only of the same file (A-508)
                sha, size, body = fetch("qemu", "img-1.0", "hda.qcow2", start=1000, same=same)
                self.assertEqual((sha, size, body.start, body.read(10**7)), (SHA, len(DATA), start, DATA[start:]))
                body.close()
            body = fetch("qemu", "img-1.0", "hda.qcow2")[2]; body.close()
            self.assertIsNone(body.local)                                       # a member: never told a path of this server
            m = self.ctl.store.get("sat1"); m.caps = {"agent_port": 8492}; self.ctl.store.upsert(m)
            body = fetch("qemu", "img-1.0", "hda.qcow2")[2]; body.close()      # this server's own agent: its file, to link (M11)
            self.assertTrue(os.path.samefile(body.local, self.ctl.image_file("qemu", "img-1.0", "hda.qcow2")[0]))
            self.assertEqual(body.local_id, ident(body.local))                 # the very file its checksum is of (C9)
            m.caps = {}; self.ctl.store.upsert(m)
            for args in [("qemu", "img-1.0", "../other/secret.txt"), ("qemu", "..", "x"), ("qemu", "img-1.0", "nope.qcow2")]:
                with self.assertRaises(images.ImageError, msg=args):
                    fetch(*args)
            # end to end through the cache, into the agent's image directory
            cache = images.Cache(os.path.join(ad, "images"), fetch, free=lambda p: 10**12)
            paths = cache.ensure("qemu", "img-1.0", [{"file": "hda.qcow2", "size": len(DATA)}])
            self.assertEqual(open(paths["hda.qcow2"], "rb").read(), DATA)
            # "Remove" on the server: asked for by name only, and only a clear no counts (Duet B-602)
            self.assertEqual([fetch.there("qemu", "img-1.0", f) for f in ("hda.qcow2", "nope.qcow2", "../x")], [True, False, images.REFUSED])
            json.dump({"m": "127.0.0.9", "p": 1}, open(os.path.join(ad, "master.json"), "w"))
            self.assertIsNone(fetch.there("qemu", "img-1.0", "nope.qcow2"))
            import ssl
            ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
            c = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=5)       # no client certificate
            c.request("GET", "/image?kind=qemu&image=img-1.0&file=hda.qcow2")
            self.assertEqual(c.getresponse().status, 403)
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()

"""The low findings of the final audit in images, accounts, folders, the command line and the SSH door (Duet B-506 to B-616)."""
import contextlib, gzip, http.client, importlib.machinery, importlib.util, io, json, os, subprocess, sys, tarfile, tempfile, threading, time, types, unittest, zipfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..")]
import own_modules
OWN = own_modules.Own()
with patch("os.makedirs"), patch.object(threading.Thread, "start"):
    import core, store, l6e_imagecommit as ic
import accounts, registry, sshcon
from eveapi import api
from test_registry import Hub, layer, sha
setUpModule, tearDownModule = OWN.done()


class Tmp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name


class Cli(Tmp):
    def test_an_ordinary_mistake_is_one_line(self):
        """B-506"""
        cli = os.path.join(HERE, "..", "..", "cli", "twinax")
        load = importlib.machinery.SourceFileLoader("cli_twinax", cli)
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("cli_twinax", load))
        load.exec_module(m)
        def gone(*a, **k):
            raise http.client.RemoteDisconnected("Remote end closed connection without response")
        for url, argv, opened, words in (("127.0.0.1", ["status"], None, "TWINAX_URL must start with http"), ("http://x", ["status"], gone, "closed connection"),
                                         ("http://x", ["apply", self.d + "/none.yaml"], None, "No such file")):
            err = io.StringIO()
            with patch.object(m, "URL", url), patch.object(m, "TOKEN", "t"), patch.object(sys, "argv", ["twinax", *argv]), \
                 patch.object(m.urllib.request, "urlopen", opened or m.urllib.request.urlopen), contextlib.redirect_stderr(err):
                self.assertEqual(m.main(), 1)
            self.assertIn(words, err.getvalue())
            self.assertEqual(err.getvalue().count("\n"), 1)


class Loaded(Tmp):
    def saved(self, arch="amd64", tags=("a/b:1",), body=b"x" * 200000, config=None):
        cfg = json.dumps({"os": "linux", "config": {}, **({"architecture": arch} if arch else {}), **(config or {})}).encode()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            for n, data in (("l.tar", layer([("app", "file", body)], zipped=False)), ("c.json", cfg),
                            ("manifest.json", json.dumps([{"Config": "c.json", "RepoTags": list(tags) or None, "Layers": ["l.tar"]}]).encode())):
                m = tarfile.TarInfo(n); m.size = len(data)
                t.addfile(m, io.BytesIO(data))
        return buf.getvalue()

    def load(self, data):
        p = self.d + "/in.tar"
        with open(p, "wb") as f:
            f.write(data)
        self.s = registry.Store(self.d + "/s", machine="x86_64")
        return self.s.load(p)

    def blobs(self):
        return [f for _, _, fs in os.walk(self.d + "/s/blobs") for f in fs]

    def test_a_cut_archive_and_one_without_a_name_leave_nothing(self):
        """B-508"""
        whole = gzip.compress(self.saved(body=os.urandom(200000)))
        for data, words in ((whole[:len(whole) // 2], "damaged"), (self.saved(tags=()), "holds no named image")):
            with self.assertRaises(registry.RegistryError) as e:
                self.load(data)
            self.assertIn(words, str(e.exception))
            self.assertEqual(self.blobs(), [])
        self.load(self.saved())
        n = len(self.blobs())
        with self.assertRaises(registry.RegistryError):          # the same layers without a name: the named image keeps them
            self.load(self.saved(tags=()))
        self.assertEqual((n, len(self.blobs())), (2, 2))
        self.assertEqual(self.s.inspect("a/b:1")["Architecture"], "amd64")

    def test_an_image_for_another_processor_is_refused_with_its_name(self):
        """B-509, B-612"""
        with self.assertRaises(registry.RegistryError) as e:
            self.load(self.saved(arch="arm64"))
        self.assertIn("a/b:1 is made for arm64", str(e.exception))
        self.assertEqual((self.blobs(), self.s.images()), ([], []))
        for arch in ("386", "", "amd64"):                        # 32-bit programs run here; one that says nothing is taken
            self.load(self.saved(arch=arch))
        hub = Hub()
        for name, arch in (("me/arm", "arm64"), ("me/pc", "amd64")):
            hub.image(name, "1", [layer([("a", "file", b"1")])], arch=arch, listed=False)
        s = registry.Store(self.d + "/p", http=hub, machine="x86_64")
        s.logins_path = self.d + "/l"
        with self.assertRaises(registry.RegistryError):
            s.pull("me/arm:1")
        self.assertEqual(len([u for u in hub.calls if "/blobs/" in u and "arm" in u and "auth" not in u]) <= 2, True)     # its layers were not fetched
        s.pull("me/pc:1")
        self.assertEqual(s.images(), ["me/pc:1"])


class Rest(unittest.TestCase):
    def test_a_folder_name_it_makes_is_one_it_moves_to(self):
        """B-510"""
        c = types.SimpleNamespace(be=types.SimpleNamespace(store=types.SimpleNamespace(path=lambda r: r, is_dir=lambda r: False)))
        for rel, want in (("/CCNA v1.1", 1), ("/a+b/c.d", 1), ("/old_one", 1), ("/a<b", 2), ("/.hidden", 2), ("/a/../b", 2)):
            self.assertEqual(api.folder_state(c, rel), want, rel)

    def test_an_account_deleted_in_other_capitals_takes_its_rights_with_it(self):
        """B-511"""
        gone = []
        acc = types.SimpleNamespace(user=lambda n: {"username": "carl"} if n.casefold() == "carl" else None, delete=lambda n: gone.append(n))
        be = types.SimpleNamespace(accounts=acc, pod_of=lambda n: 3, devices_up=lambda p: 0, account_forget=lambda n, p: gone.append((n, p)))
        api.users_delete(types.SimpleNamespace(be=be, user={"username": "admin"}), "CARL")
        self.assertEqual(gone, ["carl", ("carl", 3)])


class Uploads(Tmp):
    def test_a_disk_that_is_none_or_is_cut_is_refused(self):
        """B-611"""
        p = self.d + "/a.qcow2"
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", p, "64M"], check=True)
        subprocess.run(["qemu-io", "-f", "qcow2", "-c", "write 0 8M", p], check=True, capture_output=True)
        self.assertEqual(store.damaged(p, "vios.qcow2"), "")
        with open(p, "rb") as f, open(self.d + "/cut", "wb") as g:
            g.write(f.read(4 << 20))
        self.assertIn("cut short", store.damaged(self.d + "/cut", "VIOS.QCOW2"))
        with open(self.d + "/page", "w") as f:
            f.write("<html>" * 400)
        self.assertIn("not a qcow2", store.damaged(self.d + "/page", "junk.qcow2"))
        self.assertEqual(store.damaged(self.d + "/page", "cdrom.iso"), "")

    def test_the_install_itself_asks(self):
        with open(self.d + "/part", "w") as f:
            f.write("<html>" * 400)
        data = {"kind": "qemu", "name": "vios-1", "files": [{"filename": "junk.qcow2", "size": 2400, "convert": False, "destination": self.d + "/q/vios-1/virtioa.qcow2"}],
                "destination": self.d + "/q/vios-1/virtioa.qcow2"}
        with patch.object(store, "_upload_meta", lambda u: ("", self.d + "/m", data)), patch.object(store, "_part_path", lambda *a: self.d + "/part"), \
             patch.object(store.core, "image_free", lambda n: None), patch.object(store, "_remove_upload_files", lambda *a: None):
            with self.assertRaises(RuntimeError) as e:
                store.finish_upload_worker("u", False)
        self.assertIn("junk.qcow2 is refused", str(e.exception))
        self.assertFalse(os.path.exists(self.d + "/q/vios-1"))

    def test_a_failed_conversion_can_be_finished_or_let_go(self):
        """B-610"""
        ended = types.SimpleNamespace(poll=lambda: 1)
        row = lambda at: {"proc": ended, "type": "upload", "image_id": "u", "name": "x", "log": self.d + "/log", "started": at, "total": 5, "path": self.d + "/none"}
        meta = {"finishing": False, "error": "disk full"}
        with patch.object(core, "jobs", {"1-upload": row(1), "2-upload": row(2)}), patch.dict(sys.modules, store=store), \
             patch.object(store, "_upload_meta", lambda u: ("", "", meta)):
            self.assertEqual([j.get("again") for j in core.store_jobs()], ["u", None])        # the newest try only
            meta["finishing"] = True
            self.assertEqual([j.get("again") for j in core.store_jobs()], [None, None])
            with patch.object(store, "_upload_meta", side_effect=store.Fail(404, "no such upload")):
                self.assertEqual([j.get("again") for j in core.store_jobs()], [None, None])

    def test_a_damaged_or_locked_archive_is_the_files_fault(self):
        """B-614"""
        z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("a.unl", "<lab/>" * 500)
        z = z.getvalue()
        bad, locked = bytearray(z), bytearray(z)
        bad[60] ^= 0xFF
        locked[6] |= 1; locked[z.rindex(b"PK\x01\x02") + 8] |= 1
        t = io.BytesIO()
        with tarfile.open(fileobj=t, mode="w:gz") as f:
            m = tarfile.TarInfo("a.unl"); m.size = 90000
            f.addfile(m, io.BytesIO(os.urandom(90000)))
        t = t.getvalue()
        plain = gzip.decompress(t)
        for name, data in (("bit", bytes(bad)), ("password", bytes(locked)), ("cut zip", z[:200]), ("cut tgz", t[:len(t) // 2]), ("cut tar", plain[:40000])):
            with self.assertRaises(store.Fail, msg=name) as e:
                store.extract_labs(data)
            self.assertEqual((name, e.exception.code), (name, 400))
        self.assertEqual(store.extract_labs(z)[0][0], "a.unl")
        self.assertEqual(store.extract_labs(t)[0][0], "a.unl")
        self.assertEqual(store.extract_labs(b"<lab/>"), [("lab", b"<lab/>")])


class Images(Tmp):
    def test_the_other_parts_of_a_vmx_are_used_images(self):
        """B-613"""
        names = ["vmxvcp-18.2R1.9", "vmxvfp-18.2R1.9", "vmxvfp-17.1R1.8"]
        with open(self.d + "/a.unl", "w") as f:
            f.write('<lab name="a" id="9858adcd-4628-4df5-a179-9106e3c27500"><topology><nodes><node id="1" name="M" type="qemu" template="vmxpair" image="vmxvcp-18.2R1.9"/></nodes></topology></lab>')
        with patch.object(ic, "_listdirs", lambda d: list(names)), patch.object(core, "running_rows", lambda **k: [{"lab_id": "L", "node": 1}]), \
             patch.object(core, "lab_paths", lambda ids: {"L": "/a.unl"}), \
             patch.object(core, "lab_nodes", lambda p: {"1": {"type": "qemu", "template": "vmxpair", "image": "vmxvcp-18.2R1.9"}}):
            self.assertEqual([len(ic.labs_using(n, labs_root=self.d)) for n in names], [1, 1, 0])
            self.assertEqual([len(ic.running_users(n)) for n in names], [1, 1, 0])

    def test_router_images_can_be_removed_unless_a_device_runs_them(self):
        """B-615"""
        for p in ("iol/bin/L3.bin", "iol/bin/iourc", "dynamips/c3725.image", "dynamips/used.image"):
            os.makedirs(os.path.dirname(f"{self.d}/{p}"), exist_ok=True)
            open(f"{self.d}/{p}", "w").close()
        import imagepaths
        with patch.object(imagepaths, "roots", lambda *a, **k: [self.d]), patch.object(core, "running_rows", lambda **k: [{"lab_id": "L", "node": 1}]), \
             patch.object(core, "lab_paths", lambda ids: {"L": "/a.unl"}), patch.object(core, "lab_nodes", lambda p: {"1": {"type": "dynamips", "image": "used.image"}}):
            core.image_delete({"type": "iol", "name": "L3.bin"})
            core.image_delete({"type": "dynamips", "name": "c3725.image"})
            for kind, name, code in (("dynamips", "used.image", 409), ("iol", "iourc", 400), ("iol", "../x", 400), ("docker", "a", 400), ("iol", "L3.bin", 404)):
                with self.assertRaises(core.Fail) as e:
                    core.image_delete({"type": kind, "name": name})
                self.assertEqual(e.exception.code, code, name)
        self.assertEqual(sorted(f for _, _, fs in os.walk(self.d) for f in fs), ["iourc", "used.image"])


class Prompt(unittest.TestCase):
    def test_arrow_and_function_keys_type_nothing(self):
        """B-616"""
        for keys in (b"\x1b[A", b"\x1bOA", b"\x1b[1;5C", b"\x1b[15~", b"\x1b"):
            n = sshcon.Line()
            say, lines = n.feed(b"li" + keys)
            more, end = n.feed(b"st\r")
            if keys != b"\x1b":
                self.assertEqual((say, more), (b"li", b"st\r\n"), keys)
            self.assertEqual((lines, end), ([], ["list"]), keys)
            n = sshcon.Line()                                      # cut between two reads
            self.assertEqual(sum((n.feed(bytes([b]))[1] for b in keys + b"ls\r"), []), ["ls"], keys)


if __name__ == "__main__":
    unittest.main()

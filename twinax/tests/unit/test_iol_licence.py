"""IOL licences (user, 2026-11-30): the admin types only the 16-character key per machine in twinax; twinax writes
`<hostname> = <key>;` into the master's iourc, keeps every other line, and every member gets the file fresh at each IOL
start (member-hp kept an 11:07 copy and its IOL exited with "member-hp = <16 char license>;")."""
import os, shutil, sys, tempfile, threading, unittest, unittest.mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
sys.path.insert(0, HERE)
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import iolicence, cluster, images
import clusterstate as cs
from test_images import Fetch, DATA                       # noqa: E402


class File(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.p = os.path.join(self.d, "iol", "bin", "iourc")

    def write(self, text):
        os.makedirs(os.path.dirname(self.p), exist_ok=True)
        with open(self.p, "w") as f:
            f.write(text)

    def text(self):
        with open(self.p) as f:
            return f.read()

    def test_adds_a_line_and_keeps_the_others(self):
        self.write("[license]\ntwinax = 0123456789abcdef;\nmember-mac = fedcba9876543210;\n")
        iolicence.set_key("member-hp", "1A2B3C4D5E6F7A8B", self.p)
        self.assertEqual(self.text(), "[license]\ntwinax = 0123456789abcdef;\nmember-mac = fedcba9876543210;\nmember-hp = 1a2b3c4d5e6f7a8b;\n")
        self.assertEqual(iolicence.hosts(self.p), {"twinax", "member-mac", "member-hp"})

    def test_replaces_that_machines_line_only(self):
        self.write("[license]\ntwinax = 0123456789abcdef;\nmember-hp = 1111111111111111;\n")
        iolicence.set_key("member-hp", "1a2b3c4d5e6f7a8b;", self.p)
        self.assertEqual(self.text(), "[license]\ntwinax = 0123456789abcdef;\nmember-hp = 1a2b3c4d5e6f7a8b;\n")

    def test_makes_the_file_when_there_is_none(self):
        iolicence.set_key("twinax", "0123456789abcdef", self.p)
        self.assertEqual(self.text(), "[license]\ntwinax = 0123456789abcdef;\n")
        self.assertEqual(oct(os.stat(self.p).st_mode & 0o777), "0o644")

    def test_refuses_a_bad_key_or_name_and_changes_nothing(self):
        self.write("[license]\ntwinax = 0123456789abcdef;\n")
        for host, key in (("twinax", "123"), ("twinax", "0123456789abcdeg"), ("twinax", "0123456789abcdef0"), ("a b", "0123456789abcdef"), ("", "0123456789abcdef")):
            with self.assertRaises(ValueError, msg=(host, key)):
                iolicence.set_key(host, key, self.p)
        self.assertEqual(self.text(), "[license]\ntwinax = 0123456789abcdef;\n")


class FileSafety(File):
    """Fable review of 2026-11-30, item 4."""

    def test_a_read_error_never_rewrites_the_file_with_one_line(self):
        self.write("[license]\ntwinax = 0123456789abcdef;\nmember-mac = fedcba9876543210;\n")
        real = open
        def eio(path, *a, **k):
            if str(path) == self.p and not (a and "w" in a[0]) and "w" not in k.get("mode", ""):
                raise OSError(5, "Input/output error")
            return real(path, *a, **k)
        with unittest.mock.patch("builtins.open", eio):
            with self.assertRaises(OSError):
                iolicence.set_key("member-hp", "1a2b3c4d5e6f7a8b", self.p)
        self.assertEqual(self.text(), "[license]\ntwinax = 0123456789abcdef;\nmember-mac = fedcba9876543210;\n")

    def test_bytes_that_are_not_utf8_keep_the_page_and_pass_through(self):
        os.makedirs(os.path.dirname(self.p), exist_ok=True)
        with open(self.p, "wb") as f:
            f.write(b"# caf\xe9\n[license]\ntwinax = 0123456789abcdef;\n")
        self.assertEqual(iolicence.hosts(self.p), {"twinax"})
        iolicence.set_key("member-hp", "1a2b3c4d5e6f7a8b", self.p)
        with open(self.p, "rb") as f:
            self.assertEqual(f.read(), b"# caf\xe9\n[license]\ntwinax = 0123456789abcdef;\nmember-hp = 1a2b3c4d5e6f7a8b;\n")

    def test_saves_at_once_keep_every_line(self):
        self.write("[license]\n")
        hosts = [f"m{i}" for i in range(12)]
        ts = [threading.Thread(target=iolicence.set_key, args=(h, "0123456789abcdef", self.p)) for h in hosts]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(iolicence.hosts(self.p), set(hosts))


class DefaultFile(unittest.TestCase):
    """DEC-A item 3: with no file given, the licence file is the one imagepaths names (twinax's image folder; EVE's while
    only EVE's has one, so no line of it is lost to an empty new file)."""
    def test_the_default_file_follows_imagepaths(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        new, old = os.path.join(d, "twinax"), os.path.join(d, "addons")
        os.makedirs(os.path.join(old, "iol", "bin"))
        with open(os.path.join(old, "iol", "bin", "iourc"), "w") as f:
            f.write("[license]\nold-host = 0123456789abcdef;\n")
        import functools, imagepaths
        real = imagepaths.licence_path
        with unittest.mock.patch.object(imagepaths, "licence_path", functools.partial(real, new, old)):
            self.assertEqual(iolicence.hosts(), {"old-host"})                  # EVE's file, while only it exists
            os.makedirs(os.path.join(new, "iol", "bin"))
            iolicence.set_key("new-host", "fedcba9876543210", os.path.join(new, "iol", "bin", "iourc"))
            self.assertEqual(iolicence.hosts(), {"new-host"})                  # twinax's has one now: it is the file
            iolicence.set_key("other", "00112233445566ff")
            with open(os.path.join(new, "iol", "bin", "iourc")) as f:
                self.assertIn("other = 00112233445566ff;", f.read())


class Cluster(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.ctl = cluster.Controller(os.path.join(self.d, "cl"), sleep=lambda s: None, addons=self.d, route=lambda ip: ("198.51.100.1", False))
        self.ctl.store.upsert(cs.Member(id="hp1", name="member-hp", addr="198.51.100.2", state="healthy",
                                        caps={"iol": True, "hostname": "member-hp", "hostid": "7f641263"}, last_seen=self.ctl.now()))
        self.ctl.store.upsert(cs.Member(id="own", name="twinax", addr="198.51.100.1", state="healthy",
                                        caps={"iol": True, "agent_port": 8492}, last_seen=self.ctl.now()))
        self.ctl.store.upsert(cs.Member(id="kvm", name="laptop", addr="198.51.100.3", state="healthy", caps={"iol": False}, last_seen=self.ctl.now()))
        self.ctl.store.upsert(cs.Member(id="old", name="workstation", addr="198.51.100.4", state="healthy",          # agent 0.5.3: no
                                        caps={"arch": "x86_64"}, last_seen=self.ctl.now()))                       # iol, no hostname
        self.ctl.store.upsert(cs.Member(id="arm", name="pi", addr="198.51.100.5", state="healthy", caps={"arch": "aarch64"}, last_seen=self.ctl.now()))

    def lic(self):
        return {m["id"]: m["iol_licence"] for m in self.ctl.view()["members"]}

    def test_view_says_who_is_covered_and_the_route_writes_it(self):
        v = self.lic()
        self.assertEqual(v["hp1"], {"host": "member-hp", "covered": False})
        self.assertNotIn("hostid", next(m for m in self.ctl.view()["members"] if m["id"] == "hp1")["caps"], "no host id in the API view (LG-08)")
        self.assertIsNone(v["own"], "the agent beside the master is the master's own machine: its line is the master's")
        self.assertEqual(v["kvm"], {"host": "laptop", "covered": False}, "x86: it gets IOL with its next deps step")
        self.assertEqual(v["old"], {"host": "workstation", "covered": False}, "an old agent's machine gets the field too")
        self.assertIsNone(v["arm"], "IOL never runs on a non-x86 machine")
        self.assertIsNotNone(v["master"])
        self.assertEqual(self.ctl.set_iol_licence("hp1", "1a2b3c4d5e6f7a8b"), {"host": "member-hp", "covered": True})
        self.assertTrue(self.lic()["hp1"]["covered"])

    def test_no_licence_for_a_machine_without_iol(self):
        with self.assertRaises(ValueError):
            self.ctl.set_iol_licence("arm", "1a2b3c4d5e6f7a8b")
        with self.assertRaises(LookupError):
            self.ctl.set_iol_licence("nope", "1a2b3c4d5e6f7a8b")


class Fresh(unittest.TestCase):
    def test_the_licence_is_fetched_at_every_start_the_image_once(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        fetch = Fetch()
        cache = images.Cache(os.path.join(tmp, "images"), fetch, free=lambda p: 10**12)
        files = [{"file": "L2.bin", "size": len(DATA)}, {"file": "iourc", "size": len(DATA)}]
        cache.ensure("iol", "bin", files)
        cache.ensure("iol", "bin", files)
        self.assertEqual([c[2] for c in fetch.calls], ["L2.bin", "iourc", "iourc"])


class FreshRace(unittest.TestCase):
    def test_the_old_licence_stays_readable_while_the_new_one_comes(self):
        """Agent 0.7.7: the fresh fetch deleted iourc first; a parallel IOL start copying it found nothing."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "images", "iol", "bin", "iourc")
        seen = []
        fetch = Fetch(on_read=lambda: seen.append(os.path.exists(path)))
        cache = images.Cache(os.path.join(tmp, "images"), fetch, free=lambda p: 10**12)
        files = [{"file": "iourc", "size": len(DATA)}]
        cache.ensure("iol", "bin", files)                                  # the first copy (nothing there yet: fine)
        seen.clear()
        cache.ensure("iol", "bin", files)                                  # every later start: the old one stays readable
        self.assertTrue(seen and all(seen), seen)
        self.assertTrue(os.path.exists(path))


class FreshNeverBlocks(unittest.TestCase):
    """Fable review of 2026-11-30, item 1: the fresh fetch must never fail an IOL start that a good copy can serve."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "images")

    def first(self):
        images.Cache(self.root, Fetch(), free=lambda p: 10**12).ensure("iol", "bin", [{"file": "iourc", "size": len(DATA)}])
        return os.path.join(self.root, "iol", "bin", "iourc")

    def test_a_licence_that_grew_since_the_devices_first_start(self):
        path = self.first()
        bigger = DATA + b"twinax-x = 0123456789abcdef;\n"
        cache = images.Cache(self.root, Fetch(data=bigger), free=lambda p: 10**12)
        cache.ensure("iol", "bin", [{"file": "iourc", "size": len(DATA)}])    # the stored spec's old size
        self.assertEqual(open(path, "rb").read(), bigger)

    def test_a_failed_refresh_uses_the_copy_here(self):
        path = self.first()
        def down(kind, image, name):
            raise OSError("connection refused")
        got = images.Cache(self.root, down, free=lambda p: 10**12).ensure("iol", "bin", [{"file": "iourc", "size": len(DATA)}])
        self.assertEqual(got["iourc"], path)
        self.assertEqual(open(path, "rb").read(), DATA)

    def test_no_copy_and_no_master_still_fails(self):
        def down(kind, image, name):
            raise OSError("connection refused")
        with self.assertRaises(images.ImageError):
            images.Cache(self.root, down, free=lambda p: 10**12).ensure("iol", "bin", [{"file": "iourc", "size": 10}])

    def test_a_nearly_full_disk_still_takes_the_licence(self):
        self.first()
        images.Cache(self.root, Fetch(), free=lambda p: 1 << 20).ensure("iol", "bin", [{"file": "iourc", "size": len(DATA)}])


if __name__ == "__main__":
    unittest.main()

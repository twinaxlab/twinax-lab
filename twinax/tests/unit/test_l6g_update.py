"""Brief L6g (4): in-app update (l6g_update), its signatures (l6g_sign, RFC 8032 vectors), the release builder
(tools/l6g-release.py) and a member's own update (agent/l6g_selfupdate). Installs run with a fake command runner."""
import base64, hashlib, importlib.util, io, json, os, re, shutil, subprocess, sys, tarfile, tempfile, time, types, unittest, unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import l6g_sign, l6g_update as up
import l6g_selfupdate as su

spec = importlib.util.spec_from_file_location("l6g_release", os.path.join(HERE, "..", "..", "..", "tools", "l6g-release.py"))
rel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rel)

SK = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
PK = l6g_sign.public_of(SK)


class DownloadSums(unittest.TestCase):
    def test_openssl_checks_the_sums_and_refuses_a_changed_one(self):
        """12-21: people who download by hand check with plain openssl, no tool of ours."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for n in ("b.rpm", "a.deb"):
            with open(os.path.join(d, n), "w") as f:
                f.write(n)
        rel.sums(SK, [os.path.join(d, n) for n in ("b.rpm", "a.deb")])
        run = lambda *c: subprocess.run(c, cwd=d, capture_output=True, text=True).returncode
        check = ("openssl", "pkeyutl", "-verify", "-pubin", "-inkey", "twinax-release.pem", "-rawin", "-in", "SHA256SUMS", "-sigfile", "SHA256SUMS.sig")
        self.assertEqual((run(*check), run("sha256sum", "-c", "SHA256SUMS")), (0, 0))
        with open(os.path.join(d, "SHA256SUMS"), "a") as f:
            f.write("0" * 64 + "  c.tar\n")
        self.assertNotEqual(run(*check), 0)
        with self.assertRaises(SystemExit):
            rel.sums(SK, [os.path.join(d, "a.deb"), "/etc/hostname"])


def bare(cmd):
    """A command without its leading `env NAME=value ...` (the package installs run under a fixed environment)."""
    cmd = list(cmd)
    if cmd[:1] == ["env"]:
        cmd = cmd[1:]
        while cmd and "=" in cmd[0] and not cmd[0].startswith("-"):
            cmd = cmd[1:]
    return cmd

class Sign(unittest.TestCase):
    def test_rfc8032_vectors(self):
        sk1 = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        self.assertEqual(l6g_sign.public_of(sk1).hex(), "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        self.assertEqual(l6g_sign.sign(sk1, b"").hex(), "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertEqual(PK.hex(), "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        sig = l6g_sign.sign(SK, b"\x72")
        self.assertEqual(sig.hex(), "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00")
        self.assertTrue(l6g_sign.verify(PK, b"\x72", sig))

    def test_anything_else_fails_without_raising(self):
        sig = l6g_sign.sign(SK, b"msg")
        for pk, msg, s in ((PK, b"msh", sig), (PK, b"msg", sig[:-1] + bytes([sig[-1] ^ 1])), (b"\0" * 32, b"msg", sig),
                           (PK[:31], b"msg", sig), (PK, b"msg", b"short"), (PK, b"msg", sig[:32] + b"\xff" * 32)):
            self.assertFalse(l6g_sign.verify(pk, msg, s))


class Releases(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = self.t.name
        self.root = os.path.join(self.d, "state")
        self.addCleanup(self.t.cleanup)
        floor = unittest.mock.patch.object(up, "GO_BACK_FLOOR", "0.1.0")   # these tests build 0.3.x releases freely;
        floor.start(); self.addCleanup(floor.stop)                         # the floor's own test sets the real one

    def pkg(self, name, body=None):
        p = os.path.join(self.d, name)
        with open(p, "wb") as f:
            f.write(body or name.encode() * 10)
        return p

    def build(self, version, agent="0.8.0", out=None, sk=SK, extra=()):
        out = out or os.path.join(self.d, f"twinax-{version}.release")
        pk = [f"master:deb:{self.pkg(f'twinax-master_{version}_all.deb')}", f"agent:deb:{self.pkg(f'twinax-agent_{agent}_all.deb')}",
              f"agent:rpm:{self.pkg(f'twinax-agent-{agent}-1.noarch.rpm')}", *extra]
        rel.build(sk, version, out, pk, notes=f"notes {version}", now=0)
        return out

    def rewrite(self, path, fn):
        """Re-pack a release with fn(members dict) applied (a tampered copy)."""
        with tarfile.open(path) as tf:
            m = {x.name: tf.extractfile(x).read() for x in tf.getmembers()}
        fn(m)
        with tarfile.open(path, "w") as tf:
            for n, b in m.items():
                ti = tarfile.TarInfo(n)
                ti.size = len(b)
                tf.addfile(ti, io.BytesIO(b))
        return path

    def test_a_signed_release_verifies(self):
        man = up.verify(self.build("0.4.0"), [PK])
        self.assertEqual(man["version"], "0.4.0")
        self.assertEqual(man["files"]["twinax-agent_0.8.0_all.deb"]["version"], "0.8.0")
        with tarfile.open(os.path.join(self.d, "twinax-0.4.0.release")) as tf:
            self.assertEqual({(x.uname, x.uid) for x in tf.getmembers()}, {("root", 0), ("", 0)})    # no builder's name inside

    def test_every_tampering_is_refused(self):
        other = bytes(range(32))
        cases = {
            "no key": (lambda m: None, []),
            "other key": (lambda m: None, [l6g_sign.public_of(other)]),
            "package changed": (lambda m: m.__setitem__("twinax-master_0.4.0_all.deb", b"evil"), [PK]),
            "manifest changed": (lambda m: m.__setitem__("manifest.json", m["manifest.json"].replace(b"0.4.0", b"0.4.1")), [PK]),
            "extra file": (lambda m: m.__setitem__("evil.sh", b"rm -rf /"), [PK]),
            "missing package": (lambda m: m.pop("twinax-master_0.4.0_all.deb"), [PK]),
            "no signature": (lambda m: m.pop("manifest.sig"), [PK]),
            "path": (lambda m: m.__setitem__("../x", b"x"), [PK]),
        }
        for why, (fn, keys) in cases.items():
            p = self.rewrite(self.build("0.4.0", out=os.path.join(self.d, f"{why}.release")), fn)
            with self.assertRaises(up.Bad, msg=why):
                up.verify(p, keys)
        with open(os.path.join(self.d, "junk.release"), "wb") as f:
            f.write(b"not a tar")
        with self.assertRaises(up.Bad):
            up.verify(os.path.join(self.d, "junk.release"), [PK])

    def test_the_shipped_key_list_and_the_local_file(self):
        self.assertEqual(up.keys(files=(), shipped=[PK.hex(), "bad"]), [PK])
        f = os.path.join(self.d, "keys.json")
        with open(f, "w") as fh:
            json.dump({"keys": [{"public": PK.hex()}, {"public": "zz"}]}, fh)
        self.assertEqual(up.keys(files=(f,), shipped=[]), [PK])

    def test_add_keeps_releases_and_prunes_but_never_the_current_or_previous(self):
        for v in ("0.1.0", "0.2.0", "0.3.0", "0.4.0"):
            up.add(self.build(v), self.root, [PK])
        self.assertEqual([r["version"] for r in up.releases(self.root)], ["0.4.0", "0.3.0", "0.2.0"])
        s = up.state(self.root)
        s["current"], s["previous"] = "0.2.0", None
        up.save(s, self.root)
        up.add(self.build("0.5.0"), self.root, [PK])
        self.assertEqual([r["version"] for r in up.releases(self.root)], ["0.5.0", "0.4.0", "0.2.0"])
        self.assertFalse(os.path.exists(os.path.join(self.d, "twinax-0.5.0.release")))      # the upload is consumed

    def test_a_release_that_does_not_fit_leaves_no_half_copy(self):
        """Final audit E-05."""
        f = self.build("0.4.0")
        with unittest.mock.patch.object(up.shutil, "copyfileobj", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            up.add(f, self.root, [PK])
        self.assertEqual([n for n in os.listdir(up.rel_dir(self.root)) if n.endswith(".part")], [])
        self.assertEqual(up.add(f, self.root, [PK])["version"], "0.4.0")

    def test_install_commands_by_packaging(self):
        man = up.add(self.build("0.4.0"), self.root, [PK])
        d = os.path.join(up.rel_dir(self.root), "0.4.0")
        cmds = up.install_commands(man, d, "deb", which=lambda n: "/usr/bin/apt-get")
        self.assertEqual(bare(cmds[0])[:4], ["apt-get", "install", "-y", "-q"])
        self.assertEqual([os.path.basename(x) for x in cmds[0][-2:]], ["twinax-agent_0.8.0_all.deb", "twinax-master_0.4.0_all.deb"])
        # full review 12-06, A2: never a question, a held lock or needrestart's prompt
        for want in ("DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_SUSPEND=1", "DPkg::Lock::Timeout=120", "Dpkg::Options::=--force-confold"):
            self.assertIn(want, cmds[0])
        self.assertIn("--allow-downgrades", up.install_commands(man, d, "deb", True, which=lambda n: "/x")[0])
        rman = {**man, "files": {**{k: {**v, "pkg": "rpm"} for k, v in man["files"].items()}}}
        for down in (False, True):                                # rpm 6 refuses an unsigned package (lane proof 12-07)
            rpm = up.install_commands(rman, d, "rpm", down)[0]
            self.assertEqual(rpm[:4], ["rpm", "-U", "--replacepkgs", "--nosignature"])
            self.assertEqual("--oldpackage" in rpm, down)
            # Duet E:LIVE-3(c) 12-14: without it a power cut left 180 empty files (XFS); proven on server-1: 324 fsync
            self.assertIn(["--define", "_flush_io 1"], [rpm[i:i + 2] for i in range(len(rpm))])
        self.assertEqual(bare(up.install_commands(man, d, "deb", which=lambda n: None)[0])[:1], ["dpkg"])
        self.assertIn("DEBIAN_FRONTEND=noninteractive", up.install_commands(man, d, "deb", which=lambda n: None)[0])
        with self.assertRaises(up.Bad):
            up.install_commands(man, d, "rpm")                         # no master rpm in this release: said, not guessed

    def fake_run(self, fail_install=(), untouched=False):
        """`untouched`: a failed install that changed nothing (the package tool refused before unpacking)."""
        self.ran, held = [], [0]

        def run(cmd, **kw):
            self.ran.append(cmd)
            cmd = bare(cmd)
            if cmd[:2] == ["dpkg", "--audit"]:                 # a read: nothing half done
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            bad = cmd[0] in ("apt-get", "dpkg") and any(v in " ".join(cmd) for v in fail_install)
            if cmd[0] in ("apt-get", "dpkg") and not (bad and untouched):
                held[0] += 1                                   # what the package tool holds changed
            if cmd[:3] == ["dpkg-query", "-W", "-f=${Package} ${Version} ${Status}\n"]:
                return types.SimpleNamespace(returncode=0, stdout=f"twinax-master state {held[0]}\n", stderr="")
            known = cmd[0] not in ("dpkg-query", "rpm") or cmd == ["dpkg-query", "-W", "twinax-master"]
            return types.SimpleNamespace(returncode=1 if bad or not known else 0, stdout="", stderr="")
        return run

    def test_the_first_update_fetches_the_release_of_the_version_that_runs(self):
        """Final audit F-01: a server is installed from packages, so its own release file was never here and its first update
        was refused, for a file no page named. It is fetched; without internet the message names the file."""
        up.add(self.build("0.4.0"), self.root, [PK])
        listed = [{"version": "0.4.0", "url": "x"}, {"version": "0.3.1", "url": "https://github.com/o/r/twinax-0.3.1.release"}]
        got = []
        fetch = lambda rel, root: (got.append(rel["version"]), up.add(self.build(rel["version"]), root, [PK]))
        self.assertEqual(up.keep_installed("0.3.1", self.root, lambda: listed, fetch), "")
        self.assertEqual(up.keep_installed("0.3.1", self.root, lambda: self.fail("asked again"), fetch), "")
        self.assertEqual(got, ["0.3.1"])
        run = lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout="", stderr="")
        up.start("0.4.0", "update", "admin", self.root, run, lambda n: "/bin/" + n, installed="0.3.1")
        self.assertEqual(up.state(self.root)["current"], "0.3.1")

    def test_a_release_that_cannot_be_fetched_is_named_and_nothing_starts(self):
        up.add(self.build("0.4.0"), self.root, [PK])
        def off():
            raise OSError("no route to host")
        self.assertIn("no route", up.keep_installed("0.3.1", self.root, off))
        self.assertIn("not among", up.keep_installed("0.3.1", self.root, lambda: [], one=lambda v: None))
        self.assertEqual(up.keep_installed(None, self.root, off), "")
        with unittest.mock.patch.object(up, "GITHUB_REPO", "o/r"), self.assertRaises(up.Bad) as c:
            up.start("0.4.0", "update", "admin", self.root, None, lambda n: "/bin/" + n, installed="0.3.1")
        self.assertIn("twinax-0.3.1.release from https://github.com/o/r/releases", str(c.exception))

    def test_a_first_update_without_the_installed_release_is_not_started(self):
        """Audit 12-08, M53: on a server never updated through here nothing said which version runs, so a first update
        that did not come up skipped its way back. Now the installed version's release must be kept here first, and it
        is written down as the current one before the update's unit runs."""
        up.add(self.build("0.4.0"), self.root, [PK])
        calls = []
        run = lambda cmd, **kw: (calls.append(cmd), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1]
        for installed in (None, "0.3.1"):
            with self.assertRaises(up.Bad) as c:
                up.start("0.4.0", "update", "admin", self.root, run, lambda n: "/bin/" + n, installed=installed)
            self.assertIn("could not be undone", str(c.exception))
        self.assertEqual(calls, [])                                    # no unit was started
        self.assertIsNone(up.state(self.root)["busy"])
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):   # the unit itself holds the same rule
            got = up.run_install("0.4.0", "update", self.root, self.fake_run(), check=lambda: True, census=lambda: {},
                                 down=lambda c: None, say=lambda s: None)
        self.assertIn("could not be undone", got)
        self.assertFalse([c for c in self.ran if c[:2] == ["systemctl", "stop"]])        # said before anything stopped
        up.add(self.build("0.3.1"), self.root, [PK])                   # the file the server was installed from, uploaded
        up.start("0.4.0", "update", "admin", self.root, run, lambda n: "/bin/" + n, installed="0.3.1")
        self.assertEqual(up.state(self.root)["current"], "0.3.1")      # written down before the unit runs
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.4.0", "update", self.root, self.fake_run(fail_install=("0.4.0",)), check=lambda: True,
                                 census=lambda: {}, down=lambda c: None, say=lambda s: None)
        self.assertEqual(got, "failed, back on 0.3.1")                 # the first update has its way back

    def test_an_install_the_package_tool_refused_whole_changes_nothing_and_goes_back_from_nothing(self):
        """Audit 12-13, E1b-03: apt refused before unpacking (a held lock, a missing dependency); the update still stopped
        the server, put its stores back for code that never ran and reinstalled the running release."""
        for v in ("0.3.1", "0.4.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.3.1"
        up.save(s, self.root)
        downs = []
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.4.0", "update", self.root, self.fake_run(fail_install=("0.4.0",), untouched=True),
                                 check=lambda: True, census=lambda: {}, down=downs.append, say=lambda s: None)
        self.assertRegex(got, r"^failed: (dpkg|apt-get) ended with 1 \(nothing was changed\)$")    # the tool, never "env"
        self.assertEqual(downs, [])
        self.assertFalse([c for c in self.ran if bare(c)[:2] == ["systemctl", "stop"]])
        self.assertEqual(up.state(self.root)["current"], "0.3.1")

    def test_health_needs_accounts_that_can_be_used(self):
        """Audit 12-08, M77: the page asked answers 200 also while the account store is not ready, and says so."""
        class Page:
            status = 200

            def __init__(self, data):
                self.data = data

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"status": "success", "data": self.data}).encode()
        now = [0.0]
        tick = lambda s: now.__setitem__(0, now[0] + s)
        self.assertTrue(up.healthy(opener=lambda url, timeout=5: Page({"default": False, "user": "admin"}), sleep=tick, clock=lambda: now[0]))
        self.assertFalse(up.healthy(opener=lambda url, timeout=5: Page({"accounts": "The accounts are not ready yet"}), sleep=tick,
                                    clock=lambda: now[0], wait_s=10))
        for empty in ({}, None):                       # an empty success, or none at all, is not "the accounts work" (C17)
            self.assertFalse(up.healthy(opener=lambda url, timeout=5: Page(empty), sleep=tick, clock=lambda: now[0], wait_s=10))
        # audit 12-13, E1b-08: 300 s still starting (a cut restore finished first), then up: healthy, not "failed"
        t0 = now[0]
        def page(url, timeout=5):
            if now[0] - t0 < 300:
                raise OSError("refused")
            return Page({"default": False, "user": "admin"})
        self.assertTrue(up.healthy(opener=page, sleep=tick, clock=lambda: now[0], starting=lambda: now[0] - t0 < 300))
        t0 = now[0]                                    # never up: given up at the start limit plus the wait, never later
        self.assertFalse(up.healthy(opener=lambda url, timeout=5: Page({}), sleep=tick, clock=lambda: now[0], starting=lambda: True))
        self.assertLessEqual(now[0] - t0, up.START_S + up.HEALTH_S + 2)
        with open(os.path.join(os.path.dirname(up.__file__), "twinax.service")) as f:      # the unit's own start limit
            self.assertIn(f"TimeoutStartSec={up.START_S // 60}min", f.read())

    def test_one_update_at_a_time_whatever_the_age_of_the_first(self):
        """Audit 12-08, M76: a second update was let in once the first one's mark was an hour old."""
        for v in ("0.3.0", "0.4.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s.update(current="0.3.0", busy={"unit": "twinax-update-1", "version": "0.4.0", "mode": "update", "by": "admin", "at": int(time.time()) - 7200})
        up.save(s, self.root)
        calls = []
        run = lambda cmd, **kw: (calls.append(cmd), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1]
        with up._one_update(self.root) as mine:                        # the first install, two hours in, still holds its lock
            self.assertTrue(mine)
            with self.assertRaises(up.Bad):
                up.start("0.4.0", "update", "admin", self.root, run, lambda n: "/bin/" + n)
            got = up.run_install("0.4.0", "update", self.root, self.fake_run(), check=lambda: True, census=lambda: {},
                                 down=lambda c: None, say=lambda s: None)
            self.assertEqual(got, "failed: another update is running")
            self.assertEqual(up.state(self.root)["busy"]["unit"], "twinax-update-1")     # the other one's mark is not cleared
            self.assertEqual(self.ran, [])                                              # and the service is not touched
        self.assertEqual(calls, [])
        up.start("0.4.0", "update", "admin", self.root, run, lambda n: "/bin/" + n)   # the mark of a dead one: let in
        self.assertEqual(calls[-1][0], "systemd-run")

    def test_data_that_could_not_be_brought_back_is_part_of_the_result(self):
        """Audit 12-08, M75: the older release went back in and the result read as a clean way back."""
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.4.0"
        up.save(s, self.root)

        def down(c):
            raise up.Bad("stores.py down ended with 1: measure.json is not readable")
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.5.0", "update", self.root, self.fake_run(fail_install=("0.5.0",)), check=lambda: True,
                                 census=lambda: {}, down=down, say=lambda s: None)
        self.assertTrue(got.startswith("failed, back on 0.4.0; ITS STORED DATA COULD NOT BE BROUGHT BACK"), got)
        self.assertIn(got, [h["result"] for h in up.state(self.root)["history"]])

    def test_update_then_fallback_with_stores_brought_down(self):
        for v in ("0.3.0", "0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.3.0"                                         # what start() writes down before a first update
        up.save(s, self.root)
        downs = []
        run = self.fake_run()
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            self.assertEqual(up.run_install("0.4.0", "update", self.root, run, check=lambda: True, census=lambda: {"s": {"format": 1}},
                                            down=downs.append, say=lambda s: None), "ok")
            self.assertEqual(up.run_install("0.5.0", "update", self.root, run, check=lambda: True, census=lambda: {"s": {"format": 2}},
                                            down=downs.append, say=lambda s: None), "ok")
            s = up.state(self.root)
            self.assertEqual((s["current"], s["previous"]), ("0.5.0", "0.4.0"))
            self.assertEqual(up.run_install("0.4.0", "fallback", self.root, run, check=lambda: True, census=lambda: {},
                                            down=downs.append, say=lambda s: None), "ok")
        s = up.state(self.root)
        self.assertEqual((s["current"], s["previous"]), ("0.4.0", None))
        self.assertEqual(downs, [{"s": {"format": 2}}])                # the census taken before 0.5.0 went in
        self.assertIn(["systemctl", "stop", "twinax"], self.ran)
        self.assertEqual([h["result"] for h in s["history"]], ["ok", "ok", "ok"])
        self.assertIsNone(s["busy"])

    def test_a_go_back_across_the_rename_stops_nothing(self):
        """Review of Part 8 step 4: going back to a release older than the files' last move is refused (D5), and it
        was refused only after the server had been stopped and its stores brought down."""
        old = os.path.join(self.d, "old.release")
        rel.build(SK, "0.3.0", old, [f"master:deb:{self.pkg('twinax-master_0.3.0_all.deb')}"], notes="before the move", now=0)
        up.add(old, self.root, [PK])
        up.add(self.build("0.4.0"), self.root, [PK])
        s = up.state(self.root)
        s["current"], s["previous"], s["census"] = "0.4.0", "0.3.0", {"0.4.0": {"s": {"format": 2}}}
        up.save(s, self.root)
        downs = []
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n), \
                unittest.mock.patch.object(up, "GO_BACK_FLOOR", "0.4.0"):
            got = up.run_install("0.3.0", "fallback", self.root, self.fake_run(), check=lambda: True, census=lambda: {},
                                 down=downs.append, say=lambda s: None)
        self.assertIn("older than 0.4.0", got)
        self.assertFalse([c for c in self.ran if c[:2] == ["systemctl", "stop"]])
        self.assertEqual(downs, [])

    def test_a_stale_recorded_version_loses_to_the_running_one(self):
        """Review of Part 8 step 4: after the hand install of the renamed packages the record still said 0.3.x; the page
        showed it and every update was refused for want of its release file."""
        s = up.state(self.root)
        s["current"], s["previous"] = "0.3.8", "0.3.7"
        up.save(s, self.root)
        p = up.public(self.root, installed="0.4.0")
        self.assertEqual((p["current"], p["previous"]), ("0.4.0", None))
        with self.assertRaisesRegex(up.Bad, "previous release"):        # the stale previous is no way back
            up.start("0.3.7", "fallback", "admin", self.root, lambda *a, **k: None, lambda n: "/bin/" + n, installed="0.4.0")
        s["busy"] = {"unit": "u", "at": 0}                               # during an update the record is the truth
        up.save(s, self.root)
        with up._one_update(self.root):                                  # (its install holds the lock)
            self.assertEqual(up.public(self.root, installed="0.4.0")["current"], "0.3.8")

    def test_an_update_whose_unit_was_killed_gives_the_page_back(self):
        """Audit 12-13, E1b-02: the unit killed before its last write left `busy` for good; the page kept Install and Go
        back off and said the service was coming back, forever."""
        s = up.state(self.root)
        s.update(current="0.3.0", busy={"unit": "twinax-update-9", "version": "0.4.0", "mode": "update", "by": "admin", "at": int(time.time()) - 30})
        up.save(s, self.root)
        self.assertEqual(up.public(self.root)["busy"]["unit"], "twinax-update-9")      # started a moment ago: still its
        with up._one_update(self.root):
            self.assertFalse(up.settle_cut(self.root, now=lambda: time.time() + 3600))  # its install still runs: kept
        whole = lambda run: True                                                         # its packages verify
        self.assertTrue(up.settle_cut(self.root, now=lambda: time.time() + 3600, whole=whole))  # lock free, mark old: cut
        p = up.public(self.root)
        self.assertIsNone(p["busy"])
        self.assertTrue(p["history"][0]["result"].startswith("cut:"))
        self.assertEqual((p["history"][0]["to"], p["history"][0]["mode"]), ("0.4.0", "update"))
        self.assertFalse(up.settle_cut(self.root, whole=whole))                          # once

    def test_the_page_never_waits_on_the_package_tool(self):
        """LF-13 follow-up: the page's own settle ran rpm -V, minutes while another tool held the package database; the
        service's loop settles a cut alone."""
        s = up.state(self.root)
        s.update(current="0.3.0", busy={"unit": "twinax-update-9", "version": "0.4.0", "mode": "update", "by": "admin", "at": 1})
        up.save(s, self.root)
        with unittest.mock.patch.object(up, "settle_cut", side_effect=AssertionError("the page settled")), \
                unittest.mock.patch.object(up, "_whole_here", side_effect=AssertionError("the page ran the package check")):
            self.assertEqual(up.public(self.root)["busy"]["unit"], "twinax-update-9")

    def test_a_kept_release_is_on_the_disk_before_it_is_said_kept(self):
        """Duet E:LIVE-3(c) 12-14 (ar13): a power cut seconds after an upload left the release's four files empty; the
        update started again after the cut found no release. Each file, its folder and the folder's name are synced."""
        synced, real = [], os.fsync
        p = self.build("0.4.0")
        with unittest.mock.patch.object(up.os, "fsync", lambda fd: (synced.append(os.readlink(f"/proc/self/fd/{fd}")), real(fd))[1]):
            up.add(p, self.root, [PK])
        d = os.path.join(up.rel_dir(self.root), "0.4.0")
        for n in os.listdir(d):
            self.assertIn(os.path.join(d + ".part", n), synced)
        self.assertIn(d + ".part", synced)
        self.assertIn(up.rel_dir(self.root), synced)

    def cut_mark(self, by="admin"):
        s = up.state(self.root)
        s.update(current="0.3.0", busy={"unit": "twinax-update-9", "version": "0.4.0", "mode": "update", "by": by, "at": 1})
        up.save(s, self.root)

    def test_a_cut_that_left_the_packages_broken_starts_the_update_again_once(self):
        """Duet E:LIVE-3(c), 12-14: a power cut in rpm's transaction left 180 empty agent files and the agent down after
        the boot; the page only said "rpm -Va for a check". Now the same update starts again by itself, its mark written
        with the cut's line (never shown as not busy between), and a start again that is cut in turn is only said."""
        self.cut_mark()
        ran = []
        run = lambda cmd, **kw: (ran.append(cmd), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1]
        self.assertTrue(up.settle_cut(self.root, run=run, whole=lambda r: False))
        s = up.state(self.root)
        self.assertEqual((s["busy"]["version"], s["busy"]["mode"], s["busy"]["by"]), ("0.4.0", "update", up.REPAIR_BY))
        self.assertIn("started again by itself", s["history"][-1]["result"])
        self.assertEqual([c[0] for c in ran], ["systemd-run"])
        self.assertEqual(ran[0][-3:], ["run", "0.4.0", "update"])
        s["busy"]["at"] = 1                                                               # that one cut in turn
        up.save(s, self.root)
        self.assertTrue(up.settle_cut(self.root, run=run, whole=lambda r: False))
        self.assertIsNone(up.state(self.root)["busy"])
        self.assertEqual(len(ran), 1)                                                     # never a third try
        self.assertTrue(up.state(self.root)["history"][-1]["result"].startswith("cut: the update stopped"))

    def test_a_cut_whose_packages_are_whole_or_not_known_is_only_said(self):
        for whole in (True, None):
            self.cut_mark()
            ran = []
            run = lambda cmd, **kw: (ran.append(cmd), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1]
            self.assertTrue(up.settle_cut(self.root, run=run, whole=lambda r, w=whole: w))
            self.assertIsNone(up.state(self.root)["busy"])
            self.assertEqual(ran, [])

    def test_a_cut_after_the_new_version_was_in_is_a_finished_update(self):
        """Duet E-309: the server cut off between the install and the record ran 0.5.0 with no Go back and a "cut" line."""
        self.cut_mark()
        self.assertTrue(up.settle_cut(self.root, whole=lambda r: True, installed="0.4.0"))
        s = up.state(self.root)
        self.assertEqual((s["current"], s["previous"], s["busy"], s["history"][-1]["result"]), ("0.4.0", "0.3.0", None, "ok"))
        s.update(busy={"unit": "u", "version": "0.4.0", "mode": "update", "by": "admin", "at": 1})   # cut after the record too
        up.save(s, self.root)
        self.assertTrue(up.settle_cut(self.root, whole=lambda r: True, installed="0.4.0"))
        self.assertEqual((up.state(self.root)["current"], up.state(self.root)["previous"]), ("0.4.0", "0.3.0"))
        s = up.state(self.root)
        s.update(current="0.3.0", previous=None)
        up.save(s, self.root)
        self.cut_mark()                                                                   # cut before the packages were in
        self.assertTrue(up.settle_cut(self.root, whole=lambda r: True, installed="0.3.0"))
        s = up.state(self.root)
        self.assertEqual((s["current"], s["previous"]), ("0.3.0", None))
        self.assertTrue(s["history"][-1]["result"].startswith("cut:"))

    def test_a_release_cut_in_its_download_says_so(self):
        """Duet E-308: the page showed Python's own "unexpected end of data"."""
        p = self.build("0.4.0", extra=[f"master:rpm:{self.pkg('twinax-master-0.4.0-1.noarch.rpm', b'x' * 60000)}"])
        for keep in (0.5, 0.9):
            with open(p, "rb") as f:
                data = f.read()
            with open(p + ".cut", "wb") as f:
                f.write(data[:int(len(data) * keep)])
            with self.assertRaisesRegex(up.Bad, "not complete: download it again"):
                up.verify(p + ".cut", [PK])

    def test_two_releases_with_one_agent_version_give_the_current_ones(self):
        """Duet E-310: the first release found was served, and its sum was not the one offered."""
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        for cur in ("0.4.0", "0.5.0"):
            s = up.state(self.root)
            s["current"] = cur
            up.save(s, self.root)
            path, _ = up.agent_file("0.8.0", "twinax-agent_0.8.0_all.deb", self.root)
            self.assertIn(f"/{cur}/", path)

    def test_a_start_again_that_systemd_refuses_clears_the_mark_and_says_so(self):
        self.cut_mark()
        run = lambda cmd, **kw: types.SimpleNamespace(returncode=1, stdout="", stderr="Unit already exists")
        self.assertTrue(up.settle_cut(self.root, run=run, whole=lambda r: False))
        s = up.state(self.root)
        self.assertIsNone(s["busy"])
        self.assertIn("did not start again (Unit already exists)", s["history"][-1]["result"])

    def test_whole_packages_read_from_the_package_tool(self):
        def tool(out):
            return lambda cmd, **kw: types.SimpleNamespace(returncode=0, stderr="", stdout=next(
                (v for k, v in out.items() if " ".join(cmd).startswith(k)), ""))
        both = "twinax-master\ntwinax-agent\n"
        self.assertTrue(up.packages_whole("rpm", tool({"rpm -qa": both})))
        self.assertTrue(up.packages_whole("rpm", tool({"rpm -qa": both, "rpm -V": "S.5......  c /etc/twinax/x.json\n"})))
        self.assertFalse(up.packages_whole("rpm", tool({"rpm -qa": both, "rpm -V": "S.5......    /usr/lib/twinax-agent/bin/x\n"})))
        self.assertFalse(up.packages_whole("rpm", tool({"rpm -qa": both + "twinax-agent\n"})))     # two entries: cut mid-way
        self.assertIsNone(up.packages_whole("rpm", tool({"rpm -qa": ""})))
        self.assertIsNone(up.packages_whole("tar", tool({})))
        ok = "twinax-master ii \ntwinax-agent ii \n"
        self.assertTrue(up.packages_whole("deb", tool({"dpkg-query": ok})))
        self.assertFalse(up.packages_whole("deb", tool({"dpkg-query": "twinax-master ii \ntwinax-agent iU \n"})))
        self.assertFalse(up.packages_whole("deb", tool({"dpkg-query": ok, "dpkg --audit": "twinax-agent half configured"})))
        self.assertFalse(up.packages_whole("deb", tool({"dpkg-query": ok, "dpkg --verify": "??5??????   /opt/twinax/core.py\n"})))
        self.assertTrue(up.packages_whole("deb", tool({"dpkg-query": "twinax-master ii \ntwinax-agent rc \n"})))
        def boom(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 60)
        with self.assertRaises(up.Bad):                      # held, not "not known": asked again (review of LF-13, 2)
            up.packages_whole("rpm", boom)

    def test_the_code_that_runs_is_compared_with_its_package(self):
        """Round 3, E1-N2: install.sh copies the code the service runs; a power cut emptied that copy and both package tools
        said all was whole."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        pay, code = os.path.join(root, "payload"), os.path.join(root, "code")
        for d in (pay, code):
            for f, text in (("core.py", "a"), ("agent/net.py", "b"), ("www/app/index.html", "c"), ("__pycache__/core.cpython-314.pyc", d)):
                os.makedirs(os.path.dirname(os.path.join(d, f)), exist_ok=True)
                open(os.path.join(d, f), "w").write(text)
        open(os.path.join(pay, "install.sh"), "w").write("never copied")
        open(os.path.join(code, "naming-of-the-admin"), "w").write("theirs")
        run = lambda cmd, **kw: types.SimpleNamespace(returncode=0, stderr="", stdout="twinax-master\ntwinax-agent\n" if cmd[1] == "-qa" else "")
        for name, at in (("PAYLOAD", pay), ("HERE", code)):
            p = unittest.mock.patch.object(up, name, at, create=True)
            p.start()
            self.addCleanup(p.stop)
        whole = lambda r=run: up.packages_whole("rpm", r)
        self.assertTrue(whole())
        for f in ("core.py", "agent/net.py", "www/app/index.html"):
            p = os.path.join(code, f)
            was = open(p).read()
            open(p, "w").close()
            self.assertFalse(whole(), f)
            if f.endswith(".py"):
                os.remove(p)
                self.assertFalse(whole(), f)
            open(p, "w").write(was)
        self.assertTrue(whole())
        os.remove(os.path.join(code, "core.py"))                # a machine with the agent alone has no server to compare
        self.assertTrue(whole(lambda cmd, **kw: types.SimpleNamespace(returncode=0, stderr="", stdout="twinax-agent\n" if cmd[1] == "-qa" else "")))

    def test_a_go_back_cut_before_the_older_code_went_in_runs_no_stores_up_inside_the_service(self):
        """Reader of audit 49: settle_cut ran `stores.py up` inside the running service, whose measure store had the file
        open: a device ready before the restart wrote over the rows put back (install.sh stops the service first for this).
        The measure store now puts its kept rows back itself when it opens (test_measure.py); settle_cut only says the cut."""
        ran = []
        run = lambda cmd, **kw: (ran.append(cmd), types.SimpleNamespace(returncode=0, stdout="[]", stderr=""))[1]
        s = up.state(self.root)
        s.update(current="0.4.0", busy={"unit": "twinax-update-9", "version": "0.3.0", "mode": "fallback", "by": "admin", "at": 1})
        up.save(s, self.root)
        with unittest.mock.patch.object(up, "installed_version", lambda: "0.4.0"):      # the older package never went in
            self.assertTrue(up.settle_cut(self.root, run=run, whole=lambda r: True))
        self.assertEqual(ran, [])
        self.assertIsNone(up.state(self.root)["busy"])
        self.assertTrue(up.state(self.root)["history"][-1]["result"].startswith("cut: "))

    def test_the_files_the_installer_renames_or_puts_elsewhere_are_compared_and_a_missing_one_counts(self):
        """Audit 48: an emptied twinax-python or www/twinax-cli.py, a missing twinax-term and the unit file still read as whole."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        pay, code, unit = os.path.join(root, "payload"), os.path.join(root, "code"), os.path.join(root, "unit", "twinax.service")
        files = (("core.py", "core.py"), ("agent/twinax-python", "twinax-python"), ("cli/twinax", "www/twinax-cli.py"),
                 ("bin/x86_64/twinax-term", "bin/x86_64/twinax-term"), ("agent/bin/x86_64/twinax-iol", "agent/bin/x86_64/twinax-iol"),
                 ("twinax.service", None))
        for src, dst in files:
            for base, rel in ((pay, src), (unit if dst is None else code, dst or "")):
                path = os.path.join(base, rel) if rel else base
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, "w").write("same " + src)
        for rel in ("bin/aarch64/twinax-term", "agent/bin/bpf/x.o", "LICENSE", "install.sh"):          # never copied: not compared
            os.makedirs(os.path.dirname(os.path.join(pay, rel)), exist_ok=True)
            open(os.path.join(pay, rel), "w").write("x")
        run = lambda cmd, **kw: types.SimpleNamespace(returncode=0, stderr="", stdout="twinax-master\ntwinax-agent\n" if cmd[1] == "-qa" else "")
        for name, at in (("PAYLOAD", pay), ("HERE", code), ("UNIT", unit)):
            p = unittest.mock.patch.object(up, name, at, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.assertTrue(up.packages_whole("rpm", run))
        for src, dst in files:
            p = unit if dst is None else os.path.join(code, dst)
            was = open(p).read()
            open(p, "w").close()
            self.assertFalse(up.packages_whole("rpm", run), f"{src} emptied")
            os.remove(p)
            self.assertFalse(up.packages_whole("rpm", run), f"{src} missing")
            open(p, "w").write(was)
        self.assertTrue(up.packages_whole("rpm", run))

    def test_the_installer_writes_the_code_to_the_disk_before_it_runs(self):
        src = open(os.path.join(os.path.dirname(up.__file__), "install.sh")).read()
        self.assertIn("\nsync -f $O $UNITS", src)
        at = src.index("\nsync -f $O $UNITS")
        self.assertLess(at, src.index("\nsystemctl restart twinax\n"))
        self.assertEqual([l for l in src[at:].splitlines() if re.match(r"\s*(install|cp|mv|ln|rm -r)\b", l)], [])     # every copy is before it

    def test_a_package_tool_that_does_not_answer_keeps_the_mark_for_a_while(self):
        self.cut_mark()
        s = up.state(self.root)
        s["busy"]["at"] = int(time.time()) - 300
        up.save(s, self.root)

        def held(run):
            raise up.Bad("rpm did not answer within 60 s")
        self.assertFalse(up.settle_cut(self.root, whole=held))                       # asked again at the next tick
        self.assertIsNotNone(up.state(self.root)["busy"])
        self.assertTrue(up.settle_cut(self.root, now=lambda: time.time() + up.TOOL_WAIT_S, whole=held))
        self.assertIsNone(up.state(self.root)["busy"])                               # then only said, never for good

    def test_a_start_again_keeps_the_census_its_first_run_took(self):
        """Review of LF-13, item 1: the new code may run between the boot and the start again and move a store up; the
        start again's way back brings the stores to what the first run counted, never to a census taken after."""
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s.update(current="0.4.0", census={"0.5.0": {"first": 1}},
                 busy={"unit": "u", "version": "0.5.0", "mode": "update", "by": up.REPAIR_BY, "at": int(time.time())})
        up.save(s, self.root)
        downs, counted = [], []
        answers = iter([False, True])
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.5.0", "update", self.root, self.fake_run(), check=lambda: next(answers),
                                 census=lambda: (counted.append(1), {"later": 1})[1], down=downs.append, say=lambda *a: None)
        self.assertEqual(got, "failed, back on 0.4.0")
        self.assertEqual((counted, downs), ([], [{"first": 1}]))

    def test_a_deb_install_cut_before_is_ended_by_dpkg_before_apt_runs(self):
        """apt refuses to install while dpkg has a package half done (an install cut by a power cut): the update ends it
        with dpkg --configure -a first."""
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.4.0"
        up.save(s, self.root)
        inner = self.fake_run()

        def run(cmd, **kw):
            if bare(cmd)[:2] == ["dpkg", "--audit"] and not any("--configure" in c for c in self.ran):
                self.ran.append(cmd)
                return types.SimpleNamespace(returncode=0, stdout="twinax-agent half configured\n", stderr="")
            return inner(cmd, **kw)
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.5.0", "update", self.root, run, check=lambda: True, census=lambda: {"c": 1},
                                 down=lambda c: {}, say=lambda *a: None)
        self.assertEqual(got, "ok")
        flat = [" ".join(bare(c)) for c in self.ran]
        conf = next(i for i, c in enumerate(flat) if "--configure -a" in c)
        apt = next(i for i, c in enumerate(flat) if c.startswith("apt-get install") or " -i " in c)   # dpkg -i without apt
        self.assertLess(conf, apt)

    def test_a_cut_install_whose_scripts_ran_goes_back_whatever_the_names_say(self):
        """Duet V-11: dpkg ended the cut install first (its script put the new code in), then the new one was refused: "nothing
        was changed" was said over a server that ran half of another release."""
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.4.0"
        up.save(s, self.root)
        inner = self.fake_run(fail_install=("0.5.0",), untouched=True)

        def run(cmd, **kw):
            if bare(cmd)[:2] == ["dpkg", "--audit"] and not any("--configure" in c for c in self.ran):
                return types.SimpleNamespace(returncode=0, stdout="twinax-master half configured\n", stderr="")
            if bare(cmd)[0] == "dpkg-query" and "${Status}" in " ".join(cmd):
                return types.SimpleNamespace(returncode=0, stdout="twinax-master state 0\n", stderr="")
            return inner(cmd, **kw)
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.5.0", "update", self.root, run, check=lambda: True, census=lambda: {"c": 1}, down=lambda c: {}, say=lambda *a: None)
        self.assertEqual(got, "failed, back on 0.4.0")

    def deb_run(self, audit, **kw):
        inner = self.fake_run(fail_install=("0.5.0",), untouched=True)

        def run(cmd, **k):
            if bare(cmd)[:2] == ["dpkg", "--audit"] and not any("--configure" in c for c in self.ran):
                return types.SimpleNamespace(returncode=0, stdout=audit, stderr="")
            if bare(cmd)[0] == "dpkg-query" and "${Status}" in " ".join(cmd):
                return types.SimpleNamespace(returncode=0, stdout="twinax-master state 0\n", stderr="")
            return inner(cmd, **k)
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.4.0"
        s.update(kw)
        up.save(s, self.root)
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            return up.run_install("0.5.0", "update", self.root, run, check=lambda: True, census=lambda: {"c": 1}, down=lambda c: {}, say=lambda *a: None)

    def test_another_programs_half_done_package_is_no_sign_of_this_servers(self):
        self.assertIn("nothing was changed", self.deb_run("mysql-server half configured\n"))

    def test_the_repair_of_a_cut_install_never_waits_for_room(self):
        """It is half in already: refused for room, the server stayed half installed with no way back."""
        with unittest.mock.patch.object(up, "no_room", lambda *a: "no room"):
            self.assertIn("no room", self.deb_run("twinax-master half configured\n"))
            self.ran.clear()
            self.assertEqual(self.deb_run("twinax-master half configured\n", busy={"by": up.REPAIR_BY, "at": 1, "to": "0.5.0"}), "failed, back on 0.4.0")

    def test_a_dependency_rpm_misses_is_fetched_and_the_install_tried_again(self):
        """Duet V-10, the whole way: rpm refuses, the machine's own repositories have it, rpm once more."""
        ran, have = [], []
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v, extra=[f"master:rpm:{self.pkg(f'twinax-master-{v}-1.noarch.rpm')}"]), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.4.0"
        up.save(s, self.root)
        for repo in (True, False):
            ran.clear(); have.clear()

            def run(cmd, **kw):
                ran.append(cmd)
                c = bare(cmd)
                no = lambda: types.SimpleNamespace(returncode=1, stdout="", stderr="error: Failed dependencies:\n\tnew-thing is needed by twinax-master-0.5.0-1.noarch\n")
                if c[0] == "dnf" and "install" in c and "new-thing" in c:
                    have.extend(["new-thing"] if repo else [])
                    return types.SimpleNamespace(returncode=0 if repo else 1, stdout="", stderr="")
                if c[0] == "rpm" and any("0.5.0" in x for x in c) and not have:
                    return no()
                return types.SimpleNamespace(returncode=1 if c[0] == "dpkg-query" else 0, stdout="same\n" if c[:2] == ["rpm", "-q"] else "", stderr="")
            with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n if n in ("rpm", "dnf") else None), \
                    unittest.mock.patch.object(up, "package_kind", lambda *a, **k: "rpm", create=True), \
                    unittest.mock.patch.object(up.fetch_needs, "__defaults__", (lambda n: "/usr/bin/" + n if n in ("rpm", "dnf") else None,)):
                got = up.run_install("0.5.0", "update", self.root, run, check=lambda: True, census=lambda: {"c": 1}, down=lambda c: {}, say=lambda *a: None)
            if repo:
                self.assertEqual(got, "ok", ran)
                s = up.state(self.root); s["current"] = "0.4.0"; up.save(s, self.root)
            else:
                self.assertIn("release 0.5.0 needs new-thing", got)

    def test_going_back_never_runs_the_failed_releases_scripts_again(self):
        """Final audit E-20: the way back ran `dpkg --configure -a` first, the very script that had just failed, and stopped there."""
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.4.0"
        up.save(s, self.root)
        inner, half = self.fake_run(), [False]

        def run(cmd, **kw):
            c = " ".join(bare(cmd))
            if c == "dpkg --audit":
                return types.SimpleNamespace(returncode=0, stdout="twinax-master half configured\n" if half[0] else "", stderr="")
            if "--configure" in c:
                self.ran.append(cmd)
                return types.SimpleNamespace(returncode=1, stdout="", stderr="postinst failed")
            if ("install" in c.split() or " -i " in c) and "_0." in c:
                self.ran.append(cmd)
                half[0] = "_0.5.0" in c
                inner(["dpkg", "-i", "x"])                                     # what the package tool holds changed
                return types.SimpleNamespace(returncode=int(half[0]), stdout="", stderr="W: a word\nE: the disk is full\nnoise\n")
            return inner(cmd, **kw)
        said = []
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.5.0", "update", self.root, run, check=lambda: not half[0], census=lambda: {"c": 1}, down=lambda c: {}, say=said.append)
        self.assertEqual(got, "failed, back on 0.4.0")
        self.assertRegex("\n".join(map(str, said)), r"did not come up \(\S+ ended with 1: E: the disk is full\)")     # Duet E-311
        self.assertFalse([c for c in self.ran if "--configure" in c])

    def test_an_update_that_does_not_come_up_goes_back_by_itself(self):
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.4.0"
        up.save(s, self.root)
        answers = iter([False, True])                                  # 0.5.0 never answers; 0.4.0 does again
        downs = []
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.5.0", "update", self.root, self.fake_run(), check=lambda: next(answers), census=lambda: {"c": 1},
                                 down=downs.append, say=lambda s: None)
        self.assertEqual(got, "failed, back on 0.4.0")
        self.assertEqual(up.state(self.root)["current"], "0.4.0")
        self.assertEqual(downs, [{"c": 1}])
        self.assertIn(["systemctl", "start", "twinax"], self.ran)    # never left stopped

    def test_a_failed_package_install_also_goes_back(self):
        for v in ("0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.4.0"
        up.save(s, self.root)
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.5.0", "update", self.root, self.fake_run(fail_install=("0.5.0",)), check=lambda: True,
                                 census=lambda: {}, down=lambda c: None, say=lambda s: None)
        self.assertEqual(got, "failed, back on 0.4.0")

    def test_start_refuses_what_makes_no_sense_and_runs_in_its_own_unit(self):
        for v in ("0.3.0", "0.4.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.3.0"
        up.save(s, self.root)
        calls = []
        run = lambda cmd, **kw: (calls.append(cmd), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1]
        with self.assertRaises(up.Bad):
            up.start("9.9.9", "update", "admin", self.root, run, lambda n: "/bin/" + n)
        with self.assertRaises(up.Bad):
            up.start("0.4.0", "fallback", "admin", self.root, run, lambda n: "/bin/" + n)
        unit = up.start("0.4.0", "update", "admin", self.root, run, lambda n: "/bin/" + n)
        self.assertEqual(calls[-1][:3], ["systemd-run", "--unit", unit])
        self.assertEqual(calls[-1][-3:], ["run", "0.4.0", "update"])
        # re-audit 12-14, E1-N3: ended by a stop or a kill, the run's own `finally` never starts the service it had stopped;
        # systemd does, whatever ended it (checked on a real unit, SIGKILL included)
        after = [c for c in calls[-1] if c.startswith("--property=ExecStopPost=")]
        self.assertEqual([c.split("systemctl ", 1)[1] for c in after], ["--no-block start twinax"])
        self.assertTrue(all(c.startswith("--property=ExecStopPost=-/") for c in after), after)      # a full path; its failure is no fault
        with self.assertRaises(up.Bad):                                # one at a time
            up.start("0.4.0", "update", "admin", self.root, run, lambda n: "/bin/" + n)

    def test_the_way_back_must_have_a_package_for_this_machine(self):
        """Codex part 3, E19: a release of the installed number with RPMs only passed the check on a Debian server, and a
        failed update then had nothing to go back to."""
        rpm_only = os.path.join(self.d, "twinax-0.3.0.release")
        rel.build(SK, "0.3.0", rpm_only, [f"master:rpm:{self.pkg('twinax-master-0.3.0-1.noarch.rpm')}"], notes="rpm only", now=0)
        for path in (rpm_only, self.build("0.4.0")):
            up.add(path, self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.3.0"
        up.save(s, self.root)
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            got = up.run_install("0.4.0", "update", self.root, self.fake_run(), check=lambda: True, census=lambda: {},
                                 down=lambda c: None, say=lambda s: None)
        self.assertIn("could not be undone", got)
        self.assertIn("no master package for this machine", got)
        self.assertFalse([c for c in self.ran if c[:2] == ["systemctl", "stop"]])        # said before anything stopped

    def test_the_installed_versions_release_is_never_pruned(self):
        """Codex part 3, E21: with three newer releases kept, the installed version's release, uploaded so a first update
        could go back, was pruned at once."""
        with unittest.mock.patch.object(up, "installed_version", lambda: "0.3.1"):
            for v in ("0.5.0", "0.6.0", "0.7.0", "0.3.1"):
                up.add(self.build(v), self.root, [PK])
            self.assertIn("0.3.1", [m["version"] for m in up.releases(self.root)])
        self.assertTrue(up.installed_version())                                         # read from this tree's core.py

    def test_an_older_release_uploaded_to_go_back_to_is_kept(self):
        """Audit 12-13, E1b-04: with current, previous and installed held, the room left went to a newer kept release and
        the older one just uploaded was deleted at once."""
        with unittest.mock.patch.object(up, "installed_version", lambda: "0.7.0"):
            for v in ("0.5.0", "0.6.0", "0.7.0"):
                up.add(self.build(v), self.root, [PK])
            s = up.state(self.root)
            s["current"], s["previous"] = "0.7.0", "0.6.0"
            up.save(s, self.root)
            up.add(self.build("0.4.0"), self.root, [PK])
            self.assertIn("0.4.0", [m["version"] for m in up.releases(self.root)])

    def test_a_github_refresh_never_undoes_a_hold_set_while_it_waited(self):
        """Codex part 3, E20: the refresh read the state, waited on the network, and wrote it back whole."""
        def slow():
            up.set_hold("m7", True, self.root)                         # set by the admin while the refresh waits
            return [{"version": "0.9.0"}]
        got = up.check_github(self.root, lister=slow)
        s = up.state(self.root)
        self.assertEqual((s["holds"], got["releases"]), (["m7"], [{"version": "0.9.0"}]))

    def test_a_release_candidate_comes_before_its_release(self):
        """Codex part 3, E23: the digits alone were compared: a server on 2.0~rc1 took 2.0 for an older release."""
        order = ["1.9", "2.0-alpha1", "2.0~beta2", "2.0~rc1", "2.0~rc2", "2.0", "2.0+1", "2.0.1", "2.1", "10.0"]
        self.assertEqual(sorted(reversed(order), key=up.vkey), order)
        self.assertEqual(up.vkey("2.0"), up.vkey("2.0.0"))

    def test_two_retries_of_one_piece_write_it_once(self):
        """Audit 12-08, M95: both read the same end of the file and both wrote."""
        import threading
        uid, piece = "b" * 32, base64.b64encode(b"x" * 200000).decode()
        out = []

        def send():
            try:
                out.append(up.upload_chunk(uid, 0, piece, self.root))
            except up.Bad as e:
                out.append(str(e))
        ts = [threading.Thread(target=send) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(out, [200000] * 8)                    # the same piece again is the same piece (12-26: a lost answer ended the upload)
        self.assertEqual(os.path.getsize(os.path.join(up.upload_dir(self.root), uid + ".part")), 200000)

    def test_upload_in_pieces_then_checked(self):
        with open(self.build("0.4.0"), "rb") as f:
            data = f.read()
        uid = "a" * 32
        n = up.upload_chunk(uid, 0, base64.b64encode(data[:1000]).decode(), self.root)
        with self.assertRaises(up.Bad):
            up.upload_chunk(uid, 0, base64.b64encode(data[1000:]).decode(), self.root)     # not where the file ends
        up.upload_chunk(uid, n, base64.b64encode(data[1000:]).decode(), self.root)
        self.assertEqual(up.upload_finish(uid, self.root, [PK])["version"], "0.4.0")
        self.assertEqual(os.listdir(up.upload_dir(self.root)), [])
        up.upload_chunk("b" * 32, 0, base64.b64encode(b"junk").decode(), self.root)
        with self.assertRaises(up.Bad):
            up.upload_finish("b" * 32, self.root, [PK])
        self.assertEqual(os.listdir(up.upload_dir(self.root)), [])      # a refused file is not kept
        with self.assertRaises(up.Bad):
            up.upload_chunk("../x", 0, "", self.root)

    def test_github_listing_and_fetch(self):
        doc = [{"tag_name": "v0.5.0", "name": "0.5.0", "body": "fixes", "assets": [{"name": "twinax-0.5.0.release", "size": 9,
                "browser_download_url": "https://github.com/o/r/releases/download/v0.5.0/twinax-0.5.0.release"}]},
               {"tag_name": "v0.6.0", "prerelease": True, "assets": [{"name": "x.release"}]},
               {"tag_name": "v0.4.0", "assets": [{"name": "notes.txt"}]}]
        opener = lambda req, timeout: io.BytesIO(json.dumps(doc).encode())
        got = up.github_releases("o/r", opener)
        self.assertEqual([r["version"] for r in got], ["0.5.0"])
        with unittest.mock.patch.object(up, "GITHUB_REPO", ""):
            self.assertEqual(up.github_releases("", opener), [])
        path = self.build("0.5.0")
        man = up.github_fetch(got[0], self.root, opener=lambda req, timeout: open(path, "rb"), trusted=[PK])
        self.assertEqual(man["version"], "0.5.0")
        with self.assertRaises(up.Bad):
            up.github_fetch({"url": "https://evil.example/x.release"}, self.root, trusted=[PK])

    def test_a_download_that_breaks_is_said_and_leaves_nothing(self):
        """Final audit E-17."""
        class Cut(io.BytesIO):
            def read(self, n=-1):
                raise ConnectionResetError(104, "Connection reset by peer")
        with self.assertRaisesRegex(up.Bad, "was not downloaded: .*reset"):
            up.github_fetch({"url": "https://github.com/o/r/x.release"}, self.root, opener=lambda req, timeout: Cut(), trusted=[PK])
        self.assertEqual(os.listdir(up.upload_dir(self.root)), [])

    def test_members_get_the_agent_of_the_current_release_unless_held(self):
        up.add(self.build("0.4.0", agent="0.8.0"), self.root, [PK])
        caps = {"pkg": "deb", "arch": "x86_64", "agent": "0.7.20"}
        unittest.mock.patch.object(up, "AGENT_SELF_UPDATE", "0.7.0").start()     # the floor has its own test
        self.addCleanup(unittest.mock.patch.stopall)
        self.assertIsNone(up.agent_offer("m1", caps, self.root))        # nothing installed through the updater yet
        s = up.state(self.root)
        s["current"] = "0.4.0"
        up.save(s, self.root)
        off = up.agent_offer("m1", caps, self.root)
        self.assertEqual((off["version"], off["file"]), ("0.8.0", "twinax-agent_0.8.0_all.deb"))
        self.assertEqual(up.agent_offer("m2", {**caps, "pkg": "rpm"}, self.root)["file"], "twinax-agent-0.8.0-1.noarch.rpm")
        self.assertIsNone(up.agent_offer("m1", {**caps, "agent": "0.8.0"}, self.root))     # runs it already
        self.assertIsNone(up.agent_offer("m1", {**caps, "pkg": "tar"}, self.root))         # no package for it
        up.set_hold("m1", True, self.root)
        self.assertIsNone(up.agent_offer("m1", caps, self.root))
        self.assertEqual(up.set_hold("m1", False, self.root), [])
        p, size = up.agent_file("0.8.0", "twinax-agent_0.8.0_all.deb", self.root)
        self.assertEqual(size, os.path.getsize(p))
        for bad in (("0.8.0", "twinax-master_0.4.0_all.deb"), ("0.8.0", "../state.json"), ("9", "twinax-agent_0.8.0_all.deb")):
            with self.assertRaises((ValueError, FileNotFoundError)):
                up.agent_file(*bad, root=self.root)

    def test_a_stale_record_never_offers_an_old_releases_agent(self):
        """Re-check of Part 8 step 4: the record said 0.3.8 while 0.4.0 ran (hand install); members were offered 0.3.8's
        agent (a downgrade onto a member that runs the renamed one) and never the renamed one."""
        up.add(self.build("0.3.8", agent="0.8.13"), self.root, [PK])
        caps = {"pkg": "deb", "arch": "x86_64", "agent": "0.9.0"}
        unittest.mock.patch.object(up, "AGENT_SELF_UPDATE", "0.7.0").start()
        self.addCleanup(unittest.mock.patch.stopall)
        s = up.state(self.root)
        s["current"], s["previous"] = "0.3.8", "0.3.7"
        up.save(s, self.root)
        self.assertEqual(up.agent_offer("m1", caps, self.root)["version"], "0.8.13")    # the fault, without `installed`
        self.assertIsNone(up.agent_offer("m1", caps, self.root, installed="0.4.0"))     # 0.4.0's release not kept: nothing
        self.assertIn("Add the release file of 0.4.0", up.agent_note("m1", {**caps, "agent": "0.8.13"}, self.root, installed="0.4.0"))
        up.add(self.build("0.4.0", agent="0.9.0"), self.root, [PK])
        off = up.agent_offer("m1", {**caps, "agent": "0.8.13"}, self.root, installed="0.4.0")
        self.assertEqual((off["version"], off["file"]), ("0.9.0", "twinax-agent_0.9.0_all.deb"))
        self.assertIsNone(up.agent_offer("m1", caps, self.root, installed="0.4.0"))     # runs it already: no downgrade

    def test_a_server_updated_by_hand_still_updates_its_machines(self):
        """Duet E-304: put in with apt or dnf nothing was recorded: the machines were never offered the new agent, and the
        page said "Needs the update" with no reason."""
        caps = {"pkg": "deb", "arch": "x86_64", "agent": "0.8.13"}
        with unittest.mock.patch.object(up, "AGENT_SELF_UPDATE", "0.7.0"):
            self.assertIsNone(up.agent_offer("m1", caps, self.root, installed="0.4.0"))
            self.assertIn("Add the release file of 0.4.0", up.agent_note("m1", caps, self.root, installed="0.4.0"))
            self.assertEqual(up.agent_note("m1", {**caps, "agent": up.code_version("agent/twinax_agent.py")}, self.root, installed="0.4.0"), "")
            up.add(self.build("0.4.0", agent="0.9.0"), self.root, [PK])
            self.assertEqual(up.agent_offer("m1", caps, self.root, installed="0.4.0")["version"], "0.9.0")

    def test_packages_that_went_in_without_the_servers_code_are_a_failed_update(self):
        """Duet E-306: rpm only warns of an install script that failed; the old server answered and "ok" was written down."""
        for v in ("0.3.1", "0.4.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"] = "0.3.1"
        up.save(s, self.root)
        with unittest.mock.patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n):
            go = lambda code: up.run_install("0.4.0", "update", self.root, self.fake_run(), check=lambda: True, census=lambda: {},
                                             down=lambda c: None, say=lambda s: None, code=code)
            self.assertEqual(go(lambda: "0.3.1"), "failed, back on 0.3.1")
            self.assertEqual(up.state(self.root)["current"], "0.3.1")
            self.assertEqual(go(lambda: "0.4.0"), "ok")
        self.assertEqual(up.code_version(), __import__("re").search(r'(?m)^VERSION = "(.+)"', open(os.path.join(up.HERE, "core.py")).read())[1])

    def test_an_update_over_a_stale_record_drops_its_previous(self):
        for v in ("0.3.8", "0.4.0", "0.5.0"):
            up.add(self.build(v), self.root, [PK])
        s = up.state(self.root)
        s["current"], s["previous"] = "0.3.8", "0.3.7"
        up.save(s, self.root)
        ok = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="", stderr="")
        up.start("0.5.0", "update", "admin", self.root, ok, lambda n: "/bin/" + n, installed="0.4.0")
        s = up.state(self.root)
        self.assertEqual((s["current"], s["previous"]), ("0.4.0", None))   # a failed 0.5.0 shows no way back to 0.3.7

    def test_public_view(self):
        up.add(self.build("0.4.0"), self.root, [PK])
        v = up.public(self.root, installed="0.3.1")
        self.assertEqual(v["current"], "0.3.1")
        self.assertEqual([k["version"] for k in v["kept"]], ["0.4.0"])

    def resigned(self, fn, raw_sig=False):
        """A release whose manifest fn changed, signed again with the release key (as a careless signer would)."""
        def change(m):
            man = json.loads(m["manifest.json"])
            fn(man)
            m["manifest.json"] = json.dumps(man).encode()
            sig = l6g_sign.sign(SK, m["manifest.json"])
            m["manifest.sig"] = sig if raw_sig else sig.hex().encode()
        return self.rewrite(self.build("0.4.0", out=os.path.join(self.d, f"r{len(os.listdir(self.d))}.release")), change)

    def test_a_key_file_or_manifest_of_another_shape_is_a_sentence_never_a_500(self):
        """Audit 12-13, E1b-13: a key file holding {"keys": "abc"} or a list, and a signed manifest whose file entry is not
        an object, raised AttributeError (the Updates page and every check answered 500); a version ending in .part
        shared add()'s temp folder; a raw signature starting or ending with a space byte was cut by strip()."""
        f = os.path.join(self.d, "keys.json")
        for doc in ('{"keys": "abc"}', "[]", '{"keys": ["abc"]}', '"x"', '{"keys": [], "revoked": "x"}', "{torn"):
            with open(f, "w") as fh:
                fh.write(doc)
            with self.subTest(doc=doc), self.assertRaisesRegex(up.Bad, "keys.json"):
                up.keys(files=(f,), shipped=[PK.hex()])
        with unittest.mock.patch.object(up, "keys", side_effect=up.Bad("the release key file x is not a key list")):
            v = up.public(self.root, installed="0.3.1")
        self.assertEqual((v["keys"], v["keys_error"]), (False, "the release key file x is not a key list"))
        for why, fn in (("entry", lambda man: man["files"].update({"x.deb": "abc"})),
                        ("size", lambda man: next(iter(man["files"].values())).update(size="big")),
                        ("part", lambda man: man.update(version="0.4.0.part"))):
            with self.subTest(why=why), self.assertRaisesRegex(up.Bad, "manifest is not one twinax reads"):
                up.verify(self.resigned(fn), [PK])
        for n in range(400):                               # a raw signature whose first or last byte is white space
            note = f"n{n}"
            p = self.resigned(lambda man: man.update(notes=note), raw_sig=True)
            with tarfile.open(p) as tf:
                sig = tf.extractfile("manifest.sig").read()
            if sig[:1].isspace() or sig[-1:].isspace():
                break
        self.assertTrue(sig[:1].isspace() or sig[-1:].isspace())
        self.assertEqual(up.verify(p, [PK])["notes"], note)

    def test_keys_of_small_order_and_revoked_keys_are_never_trusted(self):
        """Audit 12-13, E1b-14: a small-order public key in the key file verified any file; no key could be withdrawn."""
        ident, zero = (1).to_bytes(32, "little"), bytes(32)
        forged = l6g_sign._enc(l6g_sign._mul(5, l6g_sign.G)) + (5).to_bytes(32, "little")     # s*G = R: any message
        self.assertFalse(l6g_sign.verify(ident, b"any release", forged))
        self.assertEqual(up.keys(files=(), shipped=[ident.hex(), zero.hex(), PK.hex()]), [PK])
        for k in (ident, zero):
            self.assertTrue(l6g_sign.weak(k))
        import l6g_release_keys
        self.assertFalse([k for k in [PK.hex()] + l6g_release_keys.KEYS if l6g_sign.weak(bytes.fromhex(k))])
        other = l6g_sign.public_of(bytes(range(32)))
        f = os.path.join(self.d, "keys.json")
        with open(f, "w") as fh:
            json.dump({"keys": [{"public": other.hex()}, {"public": ident.hex()}], "revoked": [PK.hex().upper()]}, fh)
        self.assertEqual(up.keys(files=(f,), shipped=[PK.hex()]), [other])

    def test_the_update_record_survives_a_torn_write_and_says_so(self):
        """Audit 12-13, E1b-15: state.json written without fsync could come back empty after a power cut, and an unreadable
        file was read as empty: holds, history and the way back gone without a word."""
        synced = []
        real = os.fsync
        with unittest.mock.patch.object(up.os, "fsync", lambda fd: synced.append(fd) or real(fd)):
            with up.changing(self.root) as s:
                s["current"], s["holds"] = "0.4.0", ["m1"]
            with up.changing(self.root) as s:
                s["history"] = [{"to": "0.4.0"}]
        self.assertGreaterEqual(len(synced), 4)                                  # the file and its folder, each time
        self.assertNotIn("read_error", up.state(self.root))
        with open(up._state_path(self.root), "w") as f:                          # the power cut: an empty file
            f.write("")
        s = up.state(self.root)
        self.assertEqual((s["current"], s["holds"]), ("0.4.0", ["m1"]))           # the last good copy
        self.assertIn("last good copy", s["read_error"])
        self.assertIn("last good copy", up.public(self.root, installed="0.4.0")["state_error"])
        with up.changing(self.root) as s:                                        # written again: the note is not kept
            pass
        self.assertNotIn("read_error", json.load(open(up._state_path(self.root))))
        os.remove(up._state_path(self.root) + ".last")
        with open(up._state_path(self.root), "w") as f:
            f.write("{torn")
        self.assertIn("no good copy", up.state(self.root)["read_error"])


class SelfUpdate(unittest.TestCase):
    def test_commands_by_packaging(self):
        apt = su.command("/var/x/twinax-agent_0.8.0_all.deb", "deb", which=lambda n: "/usr/bin/apt-get")
        self.assertEqual(bare(apt)[:2], ["apt-get", "install"])
        for want in ("DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_SUSPEND=1", "DPkg::Lock::Timeout=120", "--reinstall"):
            self.assertIn(want, apt)                                    # full review 12-06, A2 and item 23
        dpkg = su.command("/var/x/twinax-agent_0.8.0_all.deb", "deb", which=lambda n: None)
        self.assertEqual((bare(dpkg)[0], dpkg[-2:]), ("dpkg", ["-i", "/var/x/twinax-agent_0.8.0_all.deb"]))
        self.assertIn("TWINAX_SKIP_DEPS=1", su.command("/v/twinax-agent-0.8.0.tar", "tar")[2])     # A17: no inline deps step
        self.assertIn("--oldpackage", su.command("/v/twinax-agent-0.8.0-1.noarch.rpm", "rpm"))
        # rpm 6 refuses an unsigned package ("does not verify: no signature", lane proof 12-07): the release's own signed
        # list was checked before; the agent's and the master's commands both say so
        self.assertIn("--nosignature", su.command("/v/twinax-agent-0.8.0-1.noarch.rpm", "rpm"))
        a = su.command("/v/twinax-agent-0.8.0-1.noarch.rpm", "rpm")                  # each file on the disk (12-14)
        self.assertIn(["--define", "_flush_io 1"], [a[i:i + 2] for i in range(len(a))])
        self.assertEqual(su.command("/v/twinax-agent-0.8.0.tar", "tar")[-1], "/v/twinax-agent-0.8.0.tar")
        for bad in (("relative.deb", "deb"), ("/v/x;rm.deb", "deb"), ("/v/x.deb", "msi")):
            with self.assertRaises(ValueError):
                su.command(*bad)

    def test_install_runs_in_a_unit_of_its_own(self):
        calls = []
        run = lambda cmd, **kw: (calls.append(cmd), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1]
        unit = su.install("/v/twinax-agent_0.8.0_all.deb", "deb", "0.8.0", "0.7.20", run, lambda n: "/bin/" + n)
        self.assertEqual(calls[0][:3], ["systemd-run", "--unit", unit])

    def test_packaging(self):
        run = lambda cmd, **kw: types.SimpleNamespace(returncode=0 if cmd == ["rpm", "-q", "twinax-agent"] else 1)
        self.assertEqual(su.packaging(run, lambda n: "/bin/" + n), "rpm")
        self.assertEqual(su.packaging(run, lambda n: None), "tar")



class CrashLoopIsNotAStart(unittest.TestCase):
    """Lane l6g_5 on Ubuntu 12-14: a broken release's service restarted every 2 s (395 times); systemd says "activating"
    between restarts too, so the health wait took it for a slow start and kept the server down 15 min before going back."""

    def watch(self, *states):
        left = list(states)
        return up._start_watch(lambda *p: dict(zip(("SubState", "NRestarts"), left.pop(0))) if len(p) == 2 else {"NRestarts": left.pop(0)})

    def test_a_slow_first_start_still_counts(self):
        starting = self.watch("0", ("start", "0"), ("start", "0"))
        self.assertTrue(starting()); self.assertTrue(starting())

    def test_restarting_after_a_crash_does_not(self):
        starting = self.watch("0", ("auto-restart", "3"), ("start", "4"), ("start", "0"))
        self.assertFalse(starting())                   # between two restarts: "activating" to is-active
        self.assertFalse(starting())                   # caught inside a restart's own start: it restarted since the wait began
        self.assertTrue(starting())                    # the same start as when the wait began

    def test_a_crash_loop_is_given_up_after_the_wait_not_the_start_limit(self):
        now = [0.0]
        unit = lambda *p: {"SubState": "auto-restart", "NRestarts": str(int(now[0]))} if len(p) == 2 else {"NRestarts": "0"}
        refused = lambda url, timeout=5: (_ for _ in ()).throw(OSError("refused"))
        self.assertFalse(up.healthy(opener=refused, sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0],
                                    starting=up._start_watch(unit)))
        self.assertLessEqual(now[0], up.HEALTH_S + 2)

    def test_a_restore_that_crashed_once_and_resumed_still_counts(self):
        now, left = [0.0], [("start", "1")] * 10
        starting = up._start_watch(lambda *p: dict(zip(("SubState", "NRestarts"), left.pop(0))) if len(p) == 2 else {"NRestarts": "0"},
                                   clock=lambda: now[0])
        self.assertFalse(starting())                   # a restart's first seconds: a crash loop looks the same
        now[0] = up.SLOW_START_S
        self.assertTrue(starting())                    # still in that start 10 s on: a real start (a restore resumed)

    def test_a_first_read_without_answer_does_not_turn_the_wait_off(self):
        answers = [{}, {"SubState": "start", "NRestarts": "0"}, {"SubState": "start", "NRestarts": "0"}]
        starting = up._start_watch(lambda *p: answers.pop(0))
        self.assertTrue(starting()); self.assertTrue(starting())

    def test_no_systemctl_answer_is_no_start(self):
        self.assertFalse(up._start_watch(lambda *p: {})())
        self.assertEqual(up._unit("SubState", run=lambda *a, **k: (_ for _ in ()).throw(OSError("no systemctl"))), {})


class PackageLock(unittest.TestCase):
    """Lane on Fedora 12-14: the server's update ran `rpm -U` while the agent's first install of its device packages held
    rpm's lock; rpm gave up at once ("can't create transaction lock", nothing changed) where apt waits 120 s. The server
    and the agent both wait now, each through pm_run."""
    LOCKED = types.SimpleNamespace(returncode=2, stdout="",
                                   stderr="error: can't create transaction lock on /usr/lib/sysimage/rpm/.rpm.lock (Resource temporarily unavailable)")
    OK = types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def answers(self, *got):
        calls, left = [], list(got)
        return calls, lambda cmd, **kw: (calls.append(cmd), left.pop(0))[1]

    def test_rpm_waits_for_a_held_lock_then_installs(self):
        for mod in (up, su):
            calls, run = self.answers(self.LOCKED, self.LOCKED, self.OK)
            slept, said = [], []
            p = mod.pm_run(run, ["rpm", "-U", "x.rpm"], slept.append, lambda: 0, said.append, text=True)
            self.assertEqual((p.returncode, len(calls), slept), (0, 3, [5, 5]), mod.__name__)
            self.assertEqual(len(said), 1, mod.__name__)               # the wait is said once, never silent
            self.assertIn("rpm's lock", said[0])

    def test_it_waits_no_longer_than_apt_does(self):
        for mod in (up, su):
            t = [0]
            calls, run = self.answers(*[self.LOCKED] * 100)
            p = mod.pm_run(run, ["rpm", "-U", "x.rpm"], lambda s: t.__setitem__(0, t[0] + s), lambda: t[0])
            self.assertEqual(p.returncode, 2)
            self.assertLessEqual(t[0], mod.LOCK_WAIT + 5, mod.__name__)
            self.assertEqual(mod.LOCK_WAIT, 120)                       # apt's DPkg::Lock::Timeout=120

    def test_a_translated_lock_message_still_waits(self):
        fr = types.SimpleNamespace(returncode=2, stdout="",
                                   stderr="erreur : impossible de créer le verrou de transaction sur /var/lib/rpm/.rpm.lock")
        for mod in (up, su):
            calls, run = self.answers(fr, self.OK)
            self.assertEqual(mod.pm_run(run, ["rpm", "-U", "x.rpm"], lambda s: None, lambda: 0).returncode, 0)
            self.assertEqual(len(calls), 2, mod.__name__)

    def test_any_other_failure_is_said_at_once(self):
        other = types.SimpleNamespace(returncode=1, stdout="", stderr="error: Failed dependencies: foo is needed")
        for mod in (up, su):
            for cmd, ans in ((["rpm", "-U", "x.rpm"], other), (["apt-get", "install", "./x.deb"], self.LOCKED)):
                calls, run = self.answers(ans, self.OK)
                self.assertEqual(mod.pm_run(run, cmd, lambda s: None, lambda: 0).returncode, ans.returncode)
                self.assertEqual(len(calls), 1, (mod.__name__, cmd))

    def test_every_package_install_goes_through_it(self):
        """The class, not the one line: no install or way back runs a package command past pm_run."""
        import inspect, re
        for fn in (up._install, su._install_and_prove, su._go_back):   # queries (rpm -q) take no lock
            src = inspect.getsource(fn)
            self.assertFalse(re.findall(r"(?<!pm_)run\((?:cmd|command\()|run\(\[\"dpkg\", \"--configure", src), fn.__name__)
            self.assertIn("pm_run(run, ", src, fn.__name__)
        self.assertNotIn("--configure", inspect.getsource(su.settle_cut))        # it restarts the agent, and so ends this very repair


class GivenUpUploads(unittest.TestCase):
    def test_an_upload_left_half_done_is_swept_one_still_going_is_kept(self):
        """E1b-09: every retry takes a new id; a closed tab left its .part (up to 4 GiB) in incoming/ for good."""
        with tempfile.TemporaryDirectory() as root:
            d = up.upload_dir(root)
            old, going = os.path.join(d, "a" * 32 + ".part"), os.path.join(d, "b" * 32 + ".part")
            other = os.path.join(d, "keep.txt")
            for p in (old, going, other):
                open(p, "wb").close()
            day = time.time() - up.PART_AGE_S - 60
            os.utime(old, (day, day)); os.utime(other, (day, day))
            up.upload_dir(root)                       # the next upload sweeps
            self.assertEqual(sorted(os.listdir(d)), sorted([os.path.basename(going), "keep.txt"]))
            self.assertEqual(up.sweep_parts(os.path.join(root, "missing")), [])     # no folder: nothing, no error


if __name__ == "__main__":
    unittest.main()

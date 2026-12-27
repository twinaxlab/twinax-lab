"""Duet's findings on limits, refusals and restores (final audit, 12-26): one test per fault, red on the code before."""
import http.client, io, os, sys, tempfile, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.join(HERE, "..", "..")
sys.path[:0] = [HERE, TOP, os.path.join(TOP, "agent")]
os.environ.setdefault("TWINAX_CLUSTER_TEST", "1")
import own_modules
OWN = own_modules.Own()
with patch("os.makedirs"):                      # core makes its folders at import
    import core
import cfgrunner, labstore, pcapview, policy, registry, store, unl
import test_cfgrunner as T
import test_eveapi_api as A
import test_labfile as L
import test_registry as R
setUpModule, tearDownModule = OWN.done()


class PacketLists(unittest.TestCase):
    def test_a_growing_capture_keeps_one_list_and_all_go_with_time(self):
        """B-322: every look at a running capture kept another 60 MB, up to 64 of them, and none ever went by itself."""
        with tempfile.TemporaryDirectory() as d, patch.dict(pcapview._rows, clear=True), \
                patch.object(pcapview, "_run", lambda args: (0, b"", "", False)):
            for f in range(20):
                for size in range(1, 4):
                    p = os.path.join(d, f"{f}.pcap")
                    with open(p, "wb") as h:
                        h.write(b"x" * size)
                    pcapview.load_rows(p, "")
                    self.assertLessEqual(sum(1 for k in pcapview._rows if k[0] == p), 1)
            self.assertLessEqual(len(pcapview._rows), 8)
            self.assertTrue(pcapview._rows)
            with patch.object(pcapview.time, "time", lambda now=time.time(): now + 3600):
                for tick in [t for t in core.TICKS if t.__module__ == "pcapview"]:
                    tick()
            self.assertEqual(pcapview._rows, {})


class Refused(unittest.TestCase):
    GOOD = "hostname good\n" + "".join(f"interface Gi1/{i}\n description uplink {i}\n" for i in range(60))

    def export(self, text, before, family="nxosv9k"):
        lab = T.FakeLab(T.lab_tree({1: ("D1", family, "qemu")}, {1: before} if before else {}))
        clock = T.Clock()
        dev = T.device_for(T.EXPORT[family], clock)[0]
        dev.running, dev.head, dev.tail = text, "", ""
        doors = T.Doors(clock=clock, lab=lab, devices={1: dev}, up={1}, creds={})
        r = cfgrunner.Runner(doors, sleep=lambda s: None, clock=clock)
        return r.export("/t.yaml")["results"][0], cfgrunner.saved(lab.tree, 1)

    def test_a_refusal_is_never_kept_as_the_config(self):
        """B-323: "error: permission denied" replaced a config of 121 lines and was "exported"."""
        for family, said in (("arubacx", "Cannot execute command. Command not allowed.\n"), ("vjunosrouter", "error: permission denied: configuration\n"),
                             ("vyos", "\n  Invalid command: show [configuration]\n\n"), ("nxosv9k", "% Permission denied for the role\n"),
                             ("vtedge", "syntax error: unknown command\n"), ("mikrotik", "not enough permissions (9)\n")):
            for before in (self.GOOD, None):
                if before is None and "not enough" in said:
                    continue                                    # no config before to compare with and no known wording
                with self.subTest(said, before=bool(before)):
                    got, kept = self.export(said, before, family)
                    self.assertNotEqual(got["result"], "exported", got)
                    self.assertEqual(kept, before)

    def test_a_short_config_is_still_kept(self):
        got, kept = self.export("hostname R1\nbanner motd access is not allowed for guests\n" + "interface Gi0/0\n shutdown\n" * 3, None, "vtedge")
        self.assertEqual(got["result"], "exported", got)
        self.assertEqual(self.export("hostname R2\n", "hostname R1\nend\n", "vtedge")[0]["result"], "exported")


class PortsUp(unittest.TestCase):
    def test_a_new_devices_ports_come_up_with_its_config(self):
        """B-325: vIOS-L2 and ASA start with their ports shut, and a running config never prints "no shutdown"."""
        text = "hostname F\ninterface Gi0/0\n nameif out\n ip address 1.1.1.1 255.0.0.0\n!\ninterface Gi0/1\n shutdown\n!\ninterface Gi0/2\nroute out 0 0 1.1.1.2"
        for family in ("viosl2", "asa"):
            r, dev = T.Apply(methodName="run_apply").run_apply(family, text=text)
            self.assertEqual(r["result"], "applied", r)
            self.assertIn(f"({len(text.splitlines())} lines)", r["reason"])
            i = dev.applied.index
            self.assertEqual(dev.applied.count("no shutdown"), 2, dev.applied)
            self.assertLess(i("ip address 1.1.1.1 255.0.0.0"), i("no shutdown"))
            self.assertLess(i("no shutdown"), i("interface Gi0/1"))
            self.assertEqual(dev.applied[i("interface Gi0/2") + 1], "no shutdown")


def one_lab(ports, wide=0):
    nets = "".join(f'<network id="{i}" type="bridge" name="n{i}" left="0" top="0"/>' for i in range(1, wide + 1))
    ifs = lambda: "".join(f'<interface id="{i}" name="e{i}" type="ethernet" network_id="{i + 1}"/>' for i in range(wide))
    return (f'<lab name="one" id="{L.OLD}" version="1"><topology><nodes>' + "".join(
            f'<node id="{n}" name="R{n}" type="qemu" template="vios" image="v" ethernet="{ports}">{ifs()}</node>' for n in (1, 2))
            + f'</nodes><networks>{nets}</networks></topology></lab>')


class HostileLab(unittest.TestCase):
    def test_a_yaml_lab_has_no_more_ports_than_a_unl(self):
        """B-407: `ethernet: 100000000` in a YAML lab took the server's memory; the same lab as .unl was read with 128."""
        with tempfile.TemporaryDirectory() as d:
            labstore.write(labstore.parse(one_lab(4).encode()), d + "/a.yaml")
            with open(d + "/a.yaml") as f:
                text = f.read().replace("ethernet: 4", "ethernet: 100000000")
        self.assertIn("100000000", text)
        root = labstore.parse(text.encode()).tree.getroot()
        self.assertEqual({n.get("ethernet") for n in root.iter("node")}, {str(unl.MAX_PORTS)})


class SharedLabs(A.Base):
    def test_a_folder_never_takes_a_lab_shared_for_reading_with_it(self):
        """B-504: an editor who may only see a lab could delete it by deleting (or renaming) its folder."""
        os.makedirs(os.path.join(self.labs, "f", "in"))
        labstore.write(labstore.parse(one_lab(1).encode()), os.path.join(self.labs, "f", "in", "his.yaml"))
        asked = []

        def may(user, rel):
            asked.append(rel)
            return "you can see this lab, not change it"
        ctx = types.SimpleNamespace(be=self.be, user={"username": "amal", "role": "editor", "tenant": 1}, fields=lambda: {"path": "/g"})
        with patch.object(type(self.be), "lab_refusal", lambda s, u, r: may(u, r), create=True), \
                patch.object(A.api.api, "folder_state", lambda c, s: 1 if s == "/g" else 0):
            for call in (A.api.api.folders_delete, A.api.api.folders_put):
                r = call(ctx, "/f")
                self.assertEqual(r["code"], 403, r)
                self.assertIn("his: you can see this lab", r["message"])
        self.assertTrue(asked)
        self.assertTrue(os.path.exists(os.path.join(self.labs, "f", "in", "his.yaml")))


class QuotaAddress(unittest.TestCase):
    def test_the_apis_unl_address_is_the_same_lab(self):
        """B-501: a start through /api/labs/x.unl counted what already ran in x.yaml a second time and was refused."""
        seen = []
        with patch.object(policy, "quota_for", lambda r, t, lab, nodes: (seen.append(lab), (True, ""))[1]):
            for end in ("unl", "yaml"):
                policy.quota_ok({"ram_mb": 1}, 1, "GET", f"/api/labs/f/a.{end}/nodes/2/start")
        self.assertEqual(seen, ["/f/a.yaml"] * 2)


class CutDownload(R.Pull):
    def test_a_connection_closed_early_keeps_what_came(self):
        """B-507: a body that ended early without an error was called damaged and thrown away: a big layer never finished."""
        self.hub.image("library/alpine", "3.20", [R.BASE])
        part = os.path.join(self.root, "blobs", "sha256", R.sha(R.BASE).split(":")[1] + ".part")
        real, cut = self.hub.__call__, []

        def http_(url, headers=None, auth=None, method="GET"):
            st, hd, body = real(url, headers, auth, method)
            if "/blobs/" in url and not cut and R.sha(R.BASE) in url:
                cut.append(1)
                return st, hd, io.BytesIO(body.read()[:30])
            return st, hd, body
        self.store.http = http_
        with self.assertRaises(registry.RegistryError) as e:
            self.store.pull("alpine:3.20")
        self.assertNotIn("did not arrive whole", str(e.exception))
        self.assertEqual(os.path.getsize(part), 30)
        self.assertTrue(self.store.pull("alpine:3.20")["new"])

        class Broken(io.BytesIO):
            def read(self, *a):
                raise http.client.IncompleteRead(b"x")
        self.store.http = lambda url, *a, **k: (200, {}, Broken()) if "/manifests/" in url else real(url, *a, **k)
        with self.assertRaises(registry.RegistryError):
            self.store.pull("alpine:3.20")


class ThinDisk(unittest.TestCase):
    def test_a_thin_disk_needs_what_it_holds(self):
        """B-604: a 2 GB image of a 100 GB disk was refused as "disk full" with 60 GB free."""
        def run(cmd, **k):
            out = {"info": '{"format": "vmdk", "virtual-size": 100000000000}', "measure": '{"required": 2000000000, "fully-allocated": 1}'}
            return types.SimpleNamespace(returncode=0, stderr="", stdout=out[cmd[1]])
        with patch.object(store.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=60000000000)):
            self.assertEqual(store.plan_conversions(["/s.vmdk"], "/tmp", run)[0]["virtual_size"], 100000000000)
        with patch.object(store.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=1000000000)), self.assertRaisesRegex(RuntimeError, "disk full"):
            store.plan_conversions(["/s.vmdk"], "/tmp", run)


class Shared(unittest.TestCase):
    """C-406, C-407: a task's text is looked for as it stands; a save never writes over what somebody else saved meanwhile."""

    def test_brackets_and_stars_are_text(self):
        out = "O 10.0.2.0/24 [110/20] via 10.0.1.2\n*> 10.9.0.0/16 192.0.2.1\n"
        for want in ("10.0.2.0/24 [110/20]", "*> 10.9.0.0/16", "10.0.2.0/24", r"10\.0\.\d+\.0"):
            self.assertTrue(core.holds(want, out), want)
        for want in ("*> 10.8.0.0/16", "[110/21]x", "10.3.0.0"):
            self.assertFalse(core.holds(want, out), want)

    def test_two_windows_and_a_read_that_failed_lose_nothing(self):
        import checks, experiments
        with tempfile.TemporaryDirectory() as d, patch.object(checks, "_lab", lambda c: ("/a.yaml", L.OLD)), \
                patch.object(checks, "_path", lambda i: f"{d}/{i}.json"), patch.object(core, "lab_nodes", lambda lab: {"1": {"template": "vios"}}), \
                patch.dict(sys.modules, {"live": types.SimpleNamespace(can_edit=lambda u: None)}):
            ask = lambda **b: types.SimpleNamespace(user={}, body=b)
            one = lambda n: {"kind": "ping", "node": 1, "target": f"10.0.0.{n}", "count": 1, "min_replies": 1}
            first = checks.r_save(ask(checks=[one(1)], rev=checks.r_list(ask())["rev"]))
            checks.r_save(ask(checks=first["checks"] + [one(2)], rev=first["rev"]))
            for body in (dict(checks=first["checks"] + [one(3)], rev=first["rev"]), dict(checks=[one(4)], rev=core.version_of([]))):
                with self.assertRaises(core.Fail) as e:
                    checks.r_save(ask(**body))
                self.assertEqual(e.exception.code, 409)
            self.assertEqual([c["target"] for c in checks.r_list(ask())["checks"]], ["10.0.0.1", "10.0.0.2"])
            self.assertEqual(len(checks.r_save(ask(checks=[]))["checks"]), 0)         # a script that names no version saves as before


class WorksWith(unittest.TestCase):
    def test_an_account_that_never_signed_in_can_be_worked_with(self):
        """C-305: "mona has no pod" for every account of a class that is set up before its first day."""
        import accounts, auto
        with tempfile.TemporaryDirectory() as d, patch.object(auto, "SHARE", d + "/share.json"), patch.object(core, "need_admin", lambda u: None), \
                patch.object(core, "sql", lambda q: []), patch.object(auto, "share_get", lambda c: "ok"), \
                patch.object(accounts, "ensure_pod", lambda n: 7 if n == "mona" else (_ for _ in ()).throw(accounts.AccountError("no such account"))):
            auto.share_set(types.SimpleNamespace(user={}, body={"user": "geir", "with": "mona"}))
            with open(d + "/share.json") as f:
                self.assertEqual(f.read(), '{"geir": 7}')
            with self.assertRaises(core.Fail) as e:
                auto.share_set(types.SimpleNamespace(user={}, body={"user": "geir", "with": "nobody"}))
            self.assertEqual(e.exception.code, 404)


def load_tests(loader, tests, pattern):
    out = unittest.TestSuite()
    for c in (PacketLists, Refused, PortsUp, HostileLab, SharedLabs, QuotaAddress, CutDownload, ThinDisk, Shared, WorksWith):
        out.addTests(c(n) for n in vars(c) if n.startswith("test_"))
    return out


if __name__ == "__main__":
    unittest.main()

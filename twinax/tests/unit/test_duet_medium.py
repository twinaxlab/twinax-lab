"""What Duet's part of the final audit found, medium and low (12-27): one test per fault, red on the code before."""
import json, os, shutil, subprocess, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.join(HERE, "..", "..")
sys.path[:0] = [HERE, TOP, os.path.join(TOP, "agent")]
os.environ.setdefault("TWINAX_CLUSTER_TEST", "1")
import own_modules
OWN = own_modules.Own()
with patch("os.makedirs"):                      # core makes its folders at import
    import core
import auto, cluster, clusterstate, day0files, labstore
import test_add_node as N
import live
setUpModule, tearDownModule = OWN.done()

LAB = "2180afcd-150b-4dfa-bfa7-a1482bc92a44"


class Duplicate(N.AddNode):
    def test_a_copy_boots_as_the_original_does(self):
        """A-305: the copied config was never booted from, and a container's own day-0 texts stayed behind."""
        _, nodes = self.add(template="viosl2"); nid = max(nodes)
        lab_id = self.lab.tree.getroot().get("id")
        sent = []
        def eve(path, cookie, method="GET", body=None):
            if "/configs/" in path:
                sent.append((method, body)); return {"status": "success", "data": {"data": "hostname R1"}}
            return self.eve(path, cookie, method, body)
        with tempfile.TemporaryDirectory() as d:
            st = day0files.Store(d) if hasattr(day0files, "Store") else type(day0files.store())(d)
            st._save(lab_id, nid, {"altered": {"frr.conf": "mine"}, "plan": {}, "generated": {}})
            for on in ("1", "0"):
                N.unl._get(N.unl._nodes(self.lab.tree.getroot()), "node", nid, "node").set("config", on)
                with patch.object(N.live.core, "eve", eve, create=True), patch.object(N.live, "need_lab", lambda u: "/x.yaml"), patch.object(day0files, "store", lambda: st):
                    new = N.live.duplicate(self.lab, {"node": nid}, self.user, "c")["op"]["ids"][0]
                self.assertEqual(sent[-1], ("PUT", {"data": "hostname R1", "boot": on == "1"}))
                self.assertEqual(st._load(lab_id, new)["altered"], {"frr.conf": "mine"})


class HostileFiles(unittest.TestCase):
    def soon(self, f, seconds=10):
        out = []
        t = threading.Thread(target=lambda: out.append(f()), daemon=True); t.start(); t.join(seconds)
        self.assertTrue(out, "it never ended")
        return out[0]

    def test_groups_that_hold_each_other_end(self):
        """E-109 (a): 14 groups, each a member of all the others."""
        from movein import netlab
        g = {f"g{i}": {"members": [f"g{j}" for j in range(14) if j != i] + [f"r{i}"]} for i in range(14)}
        self.assertEqual(self.soon(lambda: netlab.members(g, "g0")), {f"r{i}" for i in range(14)})

    def test_thousands_of_one_name_get_their_numbers(self):
        """E-109 (b)."""
        from movein import labtexts
        dev = [{"key": f"s{i}", "name": "sw", "tpl": None, "net": "bridge", "x": 0, "y": 0} for i in range(3000)]
        topo = self.soon(lambda: labtexts.assemble("x", dev, [], lambda t: {}, {}, lambda a: {}, []))
        names = [n["name"] for n in (topo[0] if isinstance(topo, tuple) else topo)["networks"]]
        self.assertEqual((names[:3], len(set(names))), (["sw", "sw-2", "sw-3"], 3000))


class Python(unittest.TestCase):
    def test_a_tested_python_is_taken_before_a_newer_one(self):
        """E-409."""
        with tempfile.TemporaryDirectory() as d:
            def fake(name, minor):
                p = os.path.join(d, name)
                with open(p, "w") as f:                         # answers the version check as that Python would
                    f.write(f'#!/bin/sh\nif [ "$1" = -c ]; then top=${{2##*(3, }}; [ {minor} -le "${{top%%)*}}" ]; exit; fi\necho "{name} $*"\n')
                os.chmod(p, 0o755)
            run = lambda: subprocess.run(["/bin/sh", os.path.join(TOP, "agent", "twinax-python"), "x.py"], capture_output=True, text=True, timeout=30,
                                         env={"PATH": d, "TWINAX_PY_DIRS": d})
            fake("python3", 15)
            self.assertEqual(run().stdout, "python3 x.py\n")      # nothing else there: it runs, and the journal says so
            self.assertIn("3.10 to 3.14", run().stderr)
            fake("python3.14", 14)
            r = run(); self.assertEqual((r.stdout, r.stderr), ("python3.14 x.py\n", ""))


class GitHub(unittest.TestCase):
    def test_a_signed_in_account_is_seen_in_both_wordings(self):
        """B-315: gh changed "as" to "account", and the page said for ever that nobody was signed in."""
        for said in ("  \u2713 Logged in to github.com account ada (keyring)", "  \u2713 Logged in to github.com as ada (/root/.config/gh/hosts.yml)"):
            with patch.object(auto, "gh", lambda *a: types.SimpleNamespace(stdout=said, stderr="")):
                self.assertEqual(auto.gh_state(fresh=True)["account"], "ada")


class Images(unittest.TestCase):
    def test_a_start_waits_while_its_image_is_read_for_its_checksum(self):
        """A-102: nothing is sent before the checksum, and the wait took that for a copy that stands still."""
        c = object.__new__(cluster.Controller)
        c.hashed, c._sha, c.progress = 0, {}, lambda mid: {"qemu/x": {"state": "copying", "done": 0}}
        with tempfile.NamedTemporaryFile() as f:
            f.write(b"x" * (3 << 20)); f.flush()
            before = c._copied("m"); c.image_sha(f.name)
        self.assertGreater(c._copied("m"), before)
        c.progress = lambda mid: {"qemu/x": {"state": "ready", "done": 5}}
        self.assertEqual(c._copied("m"), 0)

    def test_a_copy_is_on_the_disk_before_it_has_its_name(self):
        """A-206."""
        import launcher
        seen = []
        with tempfile.TemporaryDirectory() as d:
            open(d + "/i", "w").close(); st = os.stat(d + "/i")
            l = object.__new__(launcher.Launcher); l._plain_failed = {}
            l.run_long = lambda c: open(c[-1], "w").close() or (0, "")
            with patch.object(launcher.os, "fsync", lambda fd: seen.append("sync")), patch.object(launcher.os, "replace", lambda a, b: seen.append("name")):
                l._convert_plain(d + "/i", d + "/i.plain", (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
        self.assertEqual(seen, ["sync", "name"])


class CopiedLabFile(unittest.TestCase):
    def test_the_devices_of_both_files_stay(self):
        """A-103: `cp ospf.yaml ospf-copy.yaml`, and the first file's devices were stopped and wiped."""
        told = []
        ctl = types.SimpleNamespace(desired=types.SimpleNamespace(data={"m": 1}, get=lambda m: {"devices": [{"lab": LAB, "node": 1}]}),
                                    sweep_orphans=lambda labs, nodes: told.append(nodes))
        with tempfile.TemporaryDirectory() as d:
            for n, ids in (("a", (1, 7)), ("b", (1, 2)), ("c", (3,))):
                open(f"{d}/{n}.yaml", "w").close()
            nodes = {"/a.yaml": (1, 7), "/b.yaml": (1, 2), "/c.yaml": (3,)}
            with patch.object(cluster, "CTL", ctl), patch.object(core, "LABS", d), patch.object(core, "_labids", {"at": 0, "map": {}, "all": {}}), \
                    patch.object(core, "lab_id_of", lambda p: "other" if p.endswith("c.yaml") else LAB), patch.object(core, "lab_nodes", lambda p: {str(i): {} for i in nodes[p]}), \
                    patch.object(core, "set_aside_lab_ids", lambda: set(), create=True), patch.dict(sys.modules, {"core": core, "labconvert": types.SimpleNamespace(sweep=lambda *a: None)}):
                for wrong in ((), "/b.yaml"):
                    if wrong: nodes[wrong] = ()                       # one of them cannot be read: nothing is concluded
                    cluster._swept[0] = 0; cluster._sweep_orphans()
        self.assertEqual(told, [{LAB: {1, 2, 7}}, {LAB: set()}])


class MemberTable(unittest.TestCase):
    def test_a_damaged_or_deleted_table_comes_back_from_its_copy(self):
        """A-104: the service did not start, and without the file every stopped device's start was refused."""
        with tempfile.TemporaryDirectory() as d:
            p = d + "/members.db"
            s = clusterstate.Store(p)
            s.upsert(clusterstate.Member(id="aa", name="one", addr="10.0.0.1")); s.upsert(clusterstate.Member(id="bb", name="two", addr="10.0.0.2")); s.remove("bb")
            for harm in (lambda: open(p, "wb").write(b"\0" * 8192), lambda: open(p, "r+b").truncate(5000), lambda: open(p, "wb").close(), lambda: os.remove(p)):
                harm()
                s = clusterstate.Store(p)
                self.assertEqual([m.name for m in s.all()], ["one"])
            s.remove("aa"); self.assertEqual(clusterstate.Store(p).all(), [])
            self.assertEqual(len([n for n in os.listdir(d) if ".broken-" in n]) > 0, True)


class BootDelays(unittest.TestCase):
    def setUp(self):
        import engine, labs
        self.d = d = tempfile.mkdtemp(); self.addCleanup(__import__("shutil").rmtree, d)
        with open(d + "/a.yaml", "w") as f:
            f.write(labstore.text(__import__("xml.etree.ElementTree", fromlist=["x"]).fromstring(
                f'<lab name="a" id="{LAB}" version="1"><topology><nodes>' + "".join(f'<node id="{n}" name="R{n}" type="qemu" template="vios" image="x" delay="{s}"/>' for n, s in ((1, 0), (3, 300))) + "</nodes></topology></lab>")))
        self.started, self.timers = [], []
        for p in (patch.object(core, "LABS", d), patch.object(core, "DATA", d), patch.object(core, "_labids", {"at": 0, "map": {}, "all": {}}),
                  patch.dict(live._delayed, {}, clear=True), patch.dict(live._pending, {}, clear=True), patch.dict(live._results, {}, clear=True),
                  patch.dict(live.RUNTIME, {"start": lambda lab, op, user, c: self.started.append((lab.path[len(d):], op["nodes"], user["lab"]))}),
                  patch.object(live, "_cluster", lambda: None)):
            p.start(); self.addCleanup(p.stop)
        self.addCleanup(engine.forget_all)
        self.engine, self.labs, self.lab = engine, labs, engine.get(d + "/a.yaml")
        mk = lambda s, fn: self.timers.append(fn) or types.SimpleNamespace(start=lambda: None, cancel=lambda: None, daemon=True)
        live._boot_delays(self.lab, LAB, [1, 3], {"username": "u", "tenant": 1, "lab": "/a.yaml"}, None, None, timer=mk)

    def test_a_lab_sent_to_the_trash_starts_nothing_any_more(self):
        """A-301."""
        self.labs.stop_devices(self.d + "/a.yaml"); self.timers[0]()
        self.assertEqual((self.started, live._delayed), ([], {}))
        live._delayed[(LAB, 3)] = 1                                       # and a wait nobody ended, its lab in the Trash
        mk = lambda s, fn: self.timers.append(fn) or types.SimpleNamespace(start=lambda: None, cancel=lambda: None, daemon=True)
        live._boot_delays(self.lab, LAB, [1, 3], {"username": "u", "tenant": 1, "lab": "/a.yaml"}, None, None, timer=mk)
        os.mkdir(self.d + "/Trash"); self.engine.forget(self.d + "/a.yaml"); os.rename(self.d + "/a.yaml", self.d + "/Trash/a.yaml")
        self.timers[-1]()
        self.assertEqual((self.started, live.delayed(LAB)), ([], set()))

    def test_a_full_disk_is_said_on_the_lab_page_until_it_takes_the_edits(self):
        """A-304: "Saved", for hours, and nothing was."""
        import errno
        told = lambda: [e["op"]["said"] for e in self.lab.history if e["op"].get("op") == "unsaved"]
        full = lambda *a: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device"))
        for _ in range(2):
            with patch.object(self.engine.os, "fsync", full), self.assertLogs(level="ERROR"):
                self.lab.apply({"op": "move", "node": 1, "left": 5, "top": 6}, "u"); self.lab._save()
        self.assertEqual((told(), self.lab.snapshot()["unsaved"]), (["the server's disk is full"], "the server's disk is full"))
        self.lab.flush()
        self.assertEqual((told(), self.lab.snapshot()["unsaved"]), (["the server's disk is full", ""], ""))

    def test_starts_in_the_queue_end_with_their_lab(self):
        with patch.dict(live._inflight, {}, clear=True), patch.object(live, "_want", lambda *a, **k: None):
            seq = live._ask(LAB, 7); live._flight(LAB, [7], "start"); stop = live._ask(LAB, 8); live._flight(LAB, [8], "stop")
            live.end_starts(LAB)
            self.assertEqual((live._latest(LAB, 7, seq), live._latest(LAB, 8, stop), live.inflight(LAB)), (False, True, {8: "stop"}))

    def test_a_lab_renamed_meanwhile_still_starts_it(self):
        self.engine.forget(self.d + "/a.yaml"); os.rename(self.d + "/a.yaml", self.d + "/b.yaml")
        self.timers[0]()
        self.assertEqual(self.started, [("/b.yaml", [3], "/b.yaml")])

    def test_it_counts_as_starting_until_its_start_took_over(self):
        """A-302."""
        self.assertEqual(live.delayed(LAB), {3})
        said = [e["op"] for e in self.lab.history if e["op"].get("op") == "state"]
        self.assertEqual([(o["node"], o["state"]) for o in said], [(3, "starting")])
        with patch.dict(live.RUNTIME, {"start": lambda *a: self.started.append(live.delayed(LAB))}):
            self.timers[0]()
        self.assertEqual((self.started, live.delayed(LAB)), ([{3}], set()))
        import enginev1
        with patch.object(enginev1.WANTED, "pending", lambda l: [{"node": 9, "verb": "stop", "since": 1}]), patch.dict(live._delayed, {(LAB, 3): 1}):
            self.assertEqual([(p["node"], p["verb"]) for p in enginev1.pending(LAB, {3, 9})], [(9, "stop"), (3, "start")])


class Wait(unittest.TestCase):
    def ask(self, nodes, results=()):
        import enginev1, enginestate, engine
        obj = {"id": LAB, "settled": True, "ready": enginestate.lab_ready(nodes, True, [n for n, *_ in results]), "nodes": nodes}
        c = types.SimpleNamespace(q={"timeout": "0"})
        with patch.object(enginev1, "_lab", lambda c: (types.SimpleNamespace(path="/x"), {})), patch.object(enginev1, "lab_read", lambda *a: obj), \
                patch.dict(live._results, {}, clear=True):
            for n, ok, why in results:
                live._result(LAB, n, "start", ok, "failed", why)
            return enginev1.r_wait(c)

    def test_a_failed_start_is_no_ready_lab_and_is_named_at_once(self):
        """A-307."""
        off = {"id": 1, "wanted": "stopped", "state": {"name": "stopped", "readiness": "unknown"}}
        a = self.ask([off], [(1, False, "not started: no memory left")])
        self.assertEqual((a["ready"], a["timed_out"], a["waiting_on"]), (False, False, [{"node": 1, "state": "stopped", "reason": "not started: no memory left"}]))
        self.assertTrue(self.ask([off])["ready"])                             # one that nobody asked to start is no failure

    def test_a_type_that_cannot_say_when_it_booted_is_named(self):
        """A-313."""
        on = lambda n, r: {"id": n, "wanted": "running", "state": {"name": "started" if r == "unknown" else "ready", "readiness": r}}
        a = self.ask([on(1, "ready"), on(2, "unknown")])
        self.assertEqual((a["ready"], a["not_known"]), (True, [2]))


class SerialWhileRunning(unittest.TestCase):
    def test_a_serial_cable_of_running_routers_counts_from_their_next_start_and_says_so(self):
        """A-312: listed "Up", nothing passed, and a deleted one went on."""
        import engine
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d); self.addCleanup(engine.forget_all)
        with open(d + "/a.yaml", "w") as f:
            f.write(labstore.text(__import__("xml.etree.ElementTree", fromlist=["x"]).fromstring(
                f'<lab name="a" id="{LAB}" version="1"><topology><nodes>' + "".join(f'<node id="{n}" name="R{n}" type="iol" template="iol" image="x" ethernet="1" serial="1"/>' for n in (1, 2, 3)) + "</nodes></topology></lab>")))
        lab = engine.get(d + "/a.yaml")
        entry = lambda n, *links: {"lab": LAB, "node": n, "type": "iol", "iol": {"links": [{"iface": i, "peer": p, "peer_iface": q} for i, p, q in links]}}
        told = [entry(1), entry(2)]
        ctl = types.SimpleNamespace(placement=types.SimpleNamespace(member_of=lambda l, n: "m"), desired=types.SimpleNamespace(get=lambda m: {"devices": told}))
        user = {"username": "admin", "role": "admin", "tenant": 0, "lab": "/a.yaml"}
        said = lambda: [(e["op"]["said"], e["op"]["ports"]) for e in lab.history if e["op"].get("op") == "serial_late"]
        cable = {"op": "serial_link", "a": {"node": 1, "iface": 1}, "b": {"node": 2, "iface": 1}}
        with patch.object(live, "_cluster", lambda: types.SimpleNamespace(CTL=ctl)), patch.object(live, "remote_running", lambda lab, **k: {1, 2}), patch.object(live, "need_known", lambda lab: None):
            live.do_op(lab.path, cable, user, "")
            self.assertEqual((said()[-1], live.serial_late(lab)), (("R1 and R2 use this serial cable from their next start", {"1": [1], "2": [1]}), {1: [1], 2: [1]}))
            told[:] = [entry(1, (1, 2, 1)), entry(2, (1, 1, 1))]                      # both started again
            self.assertEqual(live.serial_late(lab), {})
            live.do_op(lab.path, {"op": "serial_unlink", "node": 1, "iface": 1}, user, "")
            self.assertEqual(said()[-1], ("R1 and R2 keep the deleted serial cable until their next start", {"1": [1], "2": [1]}))
            live.do_op(lab.path, cable, user, "")                                    # drawn back as it was: nothing waits
            self.assertEqual(said()[-1], ("", {}))
            live.do_op(lab.path, {"op": "serial_link", "a": {"node": 3, "iface": 1}, "b": {"node": 3, "iface": 17}}, user, "")
            self.assertEqual(len(said()), 3)                                         # a stopped device: nothing to say


class OpenApi(unittest.TestCase):
    def test_the_document_is_one_a_generator_reads(self):
        """A-308: wrapped in an envelope, and no parameter of any path declared."""
        import enginev1, re
        sent = []
        c = types.SimpleNamespace(handler=types.SimpleNamespace(reply=lambda code, obj: sent.append((code, obj))))
        fn = next(f for m, rx, f in core.PATTERN_ROUTES if rx.fullmatch("/v1/openapi.json"))
        self.assertIs(fn(c), core.SENT)
        doc = sent[0][1]
        self.assertEqual((sent[0][0], doc["openapi"], doc["security"]), (200, "3.0.3", [{"token": []}]))
        ops = [(p, m, o) for p, ms in doc["paths"].items() for m, o in ms.items()]
        for p, m, o in ops:
            self.assertEqual({x["name"] for x in o["parameters"] if x["in"] == "path"}, set(re.findall(r"{(\w+)}", p)), p)
        self.assertEqual(len({o["operationId"] for *_, o in ops}), len(ops))
        import engineobj
        for m, p in list(engineobj.BODIES) + list(engineobj.QUERIES):       # none names a route that is not there
            words = next((w for end, w in engineobj.CHOICES.items() if p.endswith(end)), None)
            for q in [re.sub(r"{\w+}$", w, p) for w in words] if words else [p]:
                self.assertIn(m.lower(), doc["paths"].get("/api/twinax" + q, {}), q)


import test_launcher as T


class Starts(T.Base):
    def test_a_comma_in_a_name(self):
        """A-202."""
        L = self.launcher(); L.reconcile([T.vios(name="R1, Lab")])
        argv = self.host.units["twinax-9858adcd-2"]["argv"]
        self.assertEqual(argv[argv.index("-name") + 1], "guest=R1,, Lab")

    def test_a_start_changed_while_its_image_was_fetched_is_not_the_one_that_runs(self):
        """A-204: stopped during the copy, given another image, started again: it ran the old one."""
        gate = threading.Event()
        L = self.launcher(T.Cache(self.tmp, gate=gate), threaded=True)
        L.reconcile([T.vios()]); first = L.jobs[(T.LAB, 2)]
        L.reconcile([]); new = T.vios(image="other-1", ram=2048); L.reconcile([new])
        gate.set(); first.join(5)
        self.assertEqual(self.host.units, {}); self.assertFalse(os.path.exists(os.path.join(self.wd(), "virtioa.qcow2")))
        L.reconcile([new]); L.jobs[(T.LAB, 2)].join(5)
        argv = self.host.units["twinax-9858adcd-2"]["argv"]
        self.assertEqual(argv[argv.index("-m") + 1], "2048")
        L.reconcile([{**new, "ports": []}])                         # a cable changed meanwhile is no other start
        self.assertEqual(len(self.host.units), 1)


if __name__ == "__main__":
    unittest.main()

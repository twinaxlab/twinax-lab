"""stores.py: a rollback brings every store older code would fail on back to the format it had before the deploy, keeps
the newer file byte for byte, and a redeploy puts it back. Nothing of the user's data is lost either way."""
import importlib.util, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import measure
import stores


def old_measure():
    """The 0.7.0 measure.py, frozen in fixtures/: the code a rollback to today's live tree runs."""
    spec = importlib.util.spec_from_file_location("measure_070", os.path.join(HERE, "fixtures", "measure_070.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Measure(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.path = os.path.join(self.root, "var/lib/twinax/data/engine/measure.json")
        os.makedirs(os.path.dirname(self.path))
        measure._stores.clear()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def new_rows(self):
        m = measure.Store(self.path)
        m.add("viosl2", "viosl2-15.2", "hp", "twinax", ready_s=10.0, mark="lab/1/1")
        m.add("iol", "l2", "hp", "twinax", ready_s=3.0, mark="lab/2/1")
        return m

    def test_older_code_breaks_on_format_2_and_reads_it_after_down(self):
        with open(self.path, "w") as f:
            json.dump({"iol\tl2\thp\ttwinax": {"ready_s": [9.0], "ram_mb": []}}, f)      # what 0.7.0 left: format 1
        before = stores.census(self.root, "master")
        self.assertEqual(before["measure"]["format"], 1)
        self.new_rows()                                    # the new code ran after the deploy
        v2 = open(self.path, "rb").read()
        self.assertEqual(stores.census(self.root, "master")["measure"]["format"], 2)
        o = old_measure().Store(self.path)
        self.assertIsNone(o.get("viosl2"))                 # older code sees no figure in format 2 (silently lost to it)
        with self.assertRaises(AttributeError):            # and GET /v1/measurements (Store.all) fails
            o.all()
        did = stores.down(before, self.root, "master", stamp="s1")
        self.assertEqual([d["store"] for d in did], ["measure"])
        old = old_measure().Store(self.path)
        self.assertEqual(old.get("viosl2")["ready_s"], 10.0)            # the true figures, not the wrong format-1 ones
        self.assertEqual(open(self.path + ".v2", "rb").read(), v2)       # nothing lost: the newer file, byte for byte
        self.assertTrue(os.path.exists(self.path + ".v1"))               # the new code's own keep of format 1 stays too
        self.assertEqual(stores.census(self.root, "master")["measure"]["format"], 1)

    def test_up_after_a_redeploy_puts_the_newer_file_back_and_keeps_what_older_code_wrote(self):
        self.new_rows()
        stores.down({"measure": {"format": 1}}, self.root, "master", stamp="s1")
        old_measure().Store(self.path).add("vpcs", "vpcs", "hp", "eve", ready_s=0.4)      # the rollback window
        window = open(self.path).read()
        did = stores.up(self.root, "master", stamp="s2")
        self.assertTrue(did)
        measure._stores.clear()
        m = measure.Store(self.path)
        self.assertEqual(m.get("viosl2")["ready_s"], 10.0)
        self.assertIsNone(m.get("vpcs"))                                  # format-1 rows are never read by newer code
        kept = [f for f in os.listdir(os.path.dirname(self.path)) if f.startswith("measure.json.v1")]
        self.assertTrue(any(open(os.path.join(os.path.dirname(self.path), f)).read() == window for f in kept), kept)
        self.assertFalse(os.path.exists(self.path + ".v2"))
        m.add("viosl2", "viosl2-15.2", "hp", "twinax", ready_s=11.0, mark="lab/1/1")    # its marks came back: no double
        self.assertEqual(m.get("viosl2")["n"], 1)

    def test_absent_before_the_deploy_goes_aside_whole(self):
        self.new_rows()
        stores.down({"measure": {"format": None}}, self.root, "master", stamp="s1")
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(json.load(open(self.path + ".v2"))["v"], 2)

    def test_a_second_rollback_never_writes_over_the_first_ones_keep(self):
        self.new_rows()
        stores.down({"measure": {"format": 1}}, self.root, "master", stamp="s1")
        first = open(self.path + ".v2").read()
        with open(self.path, "w") as f:      # a newer file written meanwhile (not by measure.Store: it puts `.v2` back, audit 49)
            json.dump({"v": 2, "rows": {"iol\tl2\thp\ttwinax": {"ready_s": [4.0], "ram_mb": []}}, "marks": []}, f)
        stores.down({"measure": {"format": 1}}, self.root, "master", stamp="s2")
        self.assertEqual(open(self.path + ".v2").read(), first)
        self.assertTrue(os.path.exists(self.path + ".v2.s2"))

    def test_same_format_or_unreadable_is_left_alone(self):
        self.new_rows()
        self.assertEqual(stores.down({"measure": {"format": 2}}, self.root, "master"), [])
        with open(self.path, "w") as f:
            f.write("{not json")
        self.assertEqual(stores.down({"measure": {"format": 1}}, self.root, "master"), [])
        self.assertEqual(open(self.path).read(), "{not json")


class Pins(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_master_pins_of_step_6_go_when_no_cable_is_on_and_are_said_when_one_is(self):
        os.makedirs(os.path.join(self.root, "sys/fs/bpf/twinax/maps"))
        before = {"cable-pins": {"format": None}}
        os.makedirs(os.path.join(self.root, "var/lib/twinax/data"))
        open(os.path.join(self.root, "var/lib/twinax/data/cables.on"), "w").close()
        did = stores.down(before, self.root, "master")
        self.assertTrue(did[0]["did"][0].startswith("HAND: "))
        self.assertTrue(os.path.isdir(os.path.join(self.root, "sys/fs/bpf/twinax/maps")))
        os.unlink(os.path.join(self.root, "var/lib/twinax/data/cables.on"))
        stores.down(before, self.root, "master")
        self.assertFalse(os.path.exists(os.path.join(self.root, "sys/fs/bpf/twinax")))

    def test_no_pins_after_a_reboot_read_as_the_installed_codes_format(self):
        """12-03: an undo point taken after a reboot saw no pins (None); the rollback then asked a person to remove the
        pins the restored step-6 code makes itself. With no pins, the census says what the code in place writes."""
        os.makedirs(os.path.join(self.root, "opt/twinax"))
        path = os.path.join(self.root, "sys/fs/bpf/twinax")
        self.assertIsNone(stores._pins_master_format(path))                          # no code there: unknown
        open(os.path.join(self.root, "opt/twinax/cables.py"), "w").write('MAPS = PIN + "/maps"\n')
        self.assertEqual(stores._pins_master_format(path), 2)
        undo = stores.census(self.root, "master")                                     # the undo point, after a reboot
        self.assertEqual(undo["cable-pins"]["format"], 2)
        os.makedirs(os.path.join(path, "maps"))                                      # the new code's pins, cables on
        os.makedirs(os.path.join(self.root, "var/lib/twinax/data"))
        open(os.path.join(self.root, "var/lib/twinax/data/cables.on"), "w").close()
        did = stores.down({"cable-pins": undo["cable-pins"]}, self.root, "master")
        self.assertFalse([x for d in did for x in d.get("did", []) if x.startswith("HAND")])
        self.assertTrue(os.path.isdir(os.path.join(path, "maps")))

    def test_agent_cables_come_off_every_twinax_tap_and_only_those(self):
        os.makedirs(os.path.join(self.root, "sys/fs/bpf/twinax-agent/maps"))
        calls = []

        class R:
            stdout = ("5: nt1a2b3c4d0102@if4: <BROADCAST> mtu 1500\n6: nt3_1: <BROADCAST> mtu 1500\n"
                      "7: eth0: <BROADCAST> mtu 1500\n8: vunl0_1_0: <BROADCAST>\n")

        def run(cmd):
            calls.append(cmd)
            return R()
        did = stores.down({"agent-pins": {"format": None}}, self.root, "agent", run=run)
        dels = [c[4] for c in calls if c[:3] == ["tc", "filter", "del"]]
        self.assertEqual(dels, ["nt1a2b3c4d0102", "nt3_1"])
        self.assertTrue(all("49152" in c for c in calls if c[0] == "tc"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "sys/fs/bpf/twinax-agent")))
        self.assertEqual(did[0]["store"], "agent-pins")
        self.assertEqual(stores.down({"agent-pins": {"format": 1}}, self.root, "agent", run=run), [])


    def test_a_mirred_cable_with_no_pins_is_seen_and_taken_off(self):
        """review 1, item 9: cables made the `mirred` way pin nothing; they are found by their filters."""
        filters = {"nt3_1": "filter protocol all pref 49152 matchall chain 0\n", "nt4_1": ""}
        calls = []

        class R:
            def __init__(self, out):
                self.stdout = out

        def run(cmd):
            calls.append(cmd)
            if cmd[:2] == ["ip", "-o"]:
                return R("6: nt3_1: <BROADCAST>\n7: nt4_1: <BROADCAST>\n")
            if cmd[:3] == ["tc", "filter", "show"]:
                return R(filters.get(cmd[4], ""))
            return R("")
        old, stores.RUN[0] = stores.RUN[0], run
        try:
            self.assertEqual(stores.census(self.root, "agent")["agent-pins"]["format"], 1)
            did = stores.down({"agent-pins": {"format": None}}, self.root, "agent", run=run)
        finally:
            stores.RUN[0] = old
        self.assertEqual(did[0]["store"], "agent-pins")
        self.assertIn(["tc", "filter", "del", "dev", "nt3_1", "ingress", "pref", "49152"], calls)


class LabWall(unittest.TestCase):
    """Stack merge: a rollback to code from before the host reserve takes the wall back (that code reads device units only
    in system.slice), never by stopping a running device: with devices in the slice it is one HAND line."""
    def setUp(self):
        self.root = tempfile.mkdtemp()
        agent = os.path.join(self.root, "usr/lib/twinax-agent")
        os.makedirs(agent)
        shutil.copy(os.path.join(HERE, "..", "..", "agent", "reserve.py"), agent)
        units = os.path.join(self.root, "etc/systemd/system")
        os.makedirs(os.path.join(units, "twinaxlab.slice.d"))
        self.files = [os.path.join(units, "twinaxlab.slice"), os.path.join(units, "twinaxlab.slice.d", "50-twinax-reserve.conf")]
        for p in self.files:
            with open(p, "w") as f:
                f.write("# written by twinax (host reserve): removed by `reserve.py undo`\n")
        os.makedirs(os.path.join(self.root, "proc/sys/vm"))
        with open(os.path.join(self.root, "proc/sys/vm/min_free_kbytes"), "w") as f:
            f.write("262144")
        os.makedirs(os.path.join(self.root, "sys/fs/cgroup/twinaxlab.slice"))
        os.makedirs(os.path.join(self.root, "var/lib"))
        with open(os.path.join(self.root, "var/lib/twinax-reserve.json"), "w") as f:
            json.dump({"files": self.files, "sysctl": {"/proc/sys/vm/min_free_kbytes": 67584}}, f)
        self.calls = []

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_(self, cmd):
        self.calls.append(cmd)
        return type("R", (), {"returncode": 0, "stdout": ""})()

    def test_no_device_in_the_slice_the_wall_is_taken_back_without_an_off_mark(self):
        self.assertEqual(stores.census(self.root, "agent")["lab-wall"]["format"], 1)
        did = stores.down({"lab-wall": {"format": None}}, self.root, "agent", run=self.run_)
        self.assertEqual(did[0]["store"], "lab-wall")
        self.assertFalse(any(os.path.exists(p) for p in self.files))
        self.assertFalse(os.path.exists(os.path.join(self.root, "var/lib/twinax-reserve.json")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "var/lib/twinax-reserve.off")))   # a redeploy sets it again
        with open(os.path.join(self.root, "proc/sys/vm/min_free_kbytes")) as f:
            self.assertEqual(f.read(), "67584")
        self.assertIn(["systemctl", "daemon-reload"], self.calls)
        self.assertIsNone(stores.census(self.root, "agent")["lab-wall"]["format"])          # verify sees the census's format

    def test_a_device_in_the_slice_is_never_stopped_by_a_rollback(self):
        d = os.path.join(self.root, "sys/fs/cgroup/twinaxlab.slice/twinax-9858adcd-2.service")
        os.makedirs(d)
        with open(os.path.join(d, "cgroup.events"), "w") as f:
            f.write("populated 1\nfrozen 0\n")
        did = stores.down({"lab-wall": {"format": None}}, self.root, "agent", run=self.run_)
        self.assertTrue(did[0]["did"][0].startswith("HAND:"))
        self.assertIn("twinax-9858adcd-2.service", did[0]["did"][0])
        self.assertTrue(all(os.path.exists(p) for p in self.files))
        self.assertFalse(any(c[:2] == ["systemctl", "stop"] for c in self.calls))

    def test_a_wall_that_was_there_before_the_deploy_stays(self):
        self.assertEqual(stores.down({"lab-wall": {"format": 1}}, self.root, "agent", run=self.run_), [])
        self.assertTrue(all(os.path.exists(p) for p in self.files))


class Labs(unittest.TestCase):
    """Reviewer, ar28: Go back, the update's own way back and deploy.py's rollback left every lab as YAML, which the older
    release does not list. All three call stores.down."""
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = t.name
        self.labs, self.data = t.name + "/var/lib/twinax/labs", t.name + "/var/lib/twinax/data"
        os.makedirs(self.labs + "/class"), os.makedirs(self.data)

    def test_a_way_back_gives_the_older_release_its_labs(self):
        self.assertEqual(stores.census(self.root, "master")["labs"]["format"], 1)     # no lab yet, and older code in place
        shutil.copy(os.path.join(HERE, "fixtures", "sample.unl"), self.labs + "/class/a.unl")
        self.assertEqual(stores.census(self.root, "master")["labs"]["format"], 1)
        before = stores.census(self.root, "master")
        self.assertEqual([], stores.down(before, self.root, "master"))
        sys.path.insert(0, os.path.join(HERE, "..", ".."))
        import labconvert
        labconvert.sweep(self.labs, self.data + "/labs-unl")
        open(self.labs + "/torn.yaml", "w").write("version: 1\nnodes: [")
        self.assertEqual(stores.census(self.root, "master")["labs"]["format"], 2)
        self.assertEqual([], stores.down(stores.census(self.root, "master"), self.root, "master"), "the same format: nothing to do")
        run = lambda cmd: subprocess.run(cmd, capture_output=True, text=True)
        older = {k: v for k, v in before.items() if k != "labs"}                   # taken by a release that knew no such store
        (did,) = stores.down(older, self.root, "master", run=run)
        self.assertEqual(["a.unl"], os.listdir(self.labs + "/class"))
        self.assertTrue(did["did"][0].startswith("1 lab(s) back"), did)
        self.assertTrue(any(l.startswith("HAND:") and "torn.yaml" in l for l in did["did"]), did)

    def test_with_no_lab_yet_the_code_in_place_says_what_the_next_one_will_be(self):
        self.assertEqual(stores.census(self.root, "master")["labs"]["format"], 1)
        self.code("import labconvert")
        self.assertEqual(stores.census(self.root, "master")["labs"]["format"], 2)

    def code(self, text):
        os.makedirs(self.root + "/opt/twinax", exist_ok=True)
        with open(self.root + "/opt/twinax/labs.py", "w") as f:
            f.write(text)

    def test_one_yaml_file_under_older_code_does_not_make_its_labs_converted(self):
        """Reviewer, ar28: the census then said 2, and the rollback of a later deploy left every lab as YAML."""
        self.code("# ar27")
        open(self.labs + "/compose.yaml", "w").write("version: 3\n")
        self.assertEqual(stores.census(self.root, "master")["labs"]["format"], 1)
        self.code("import labconvert")
        self.assertEqual(stores.census(self.root, "master")["labs"]["format"], 2)

    def test_the_way_back_is_not_held_to_the_limit_of_a_quick_command(self):
        """Reviewer, ar28: it ran under the 30 s meant for `ip` and `tc`, and was killed half-way with many save points."""
        open(self.labs + "/a.yaml", "w").write("version: 1\n")
        with mock.patch.object(stores.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "1 lab(s) back", "")) as ran:
            stores.down({}, self.root, "master")
        self.assertIn("--back", ran.call_args.args[0])
        self.assertGreaterEqual(ran.call_args.kwargs["timeout"], 1500)

    def test_a_way_back_that_did_not_run_is_never_taken_for_done(self):
        open(self.labs + "/a.yaml", "w").write("version: 1\n")
        with self.assertRaises(RuntimeError):
            stores.down({}, self.root, "master", run=lambda cmd: subprocess.CompletedProcess(cmd, 1, "", "Killed"))


class Registry(unittest.TestCase):
    def test_every_store_names_its_formats_and_what_older_code_does(self):
        for s in stores.STORES:
            self.assertIn(s["side"], ("master", "agent"), s["name"])
            self.assertIn(s["older"], ("reads", "ignores", "breaks"), s["name"])
            self.assertTrue(s["formats"], s["name"])
            if s["older"] == "breaks":
                self.assertTrue(callable(s.get("down")) and callable(s.get("detect")), s["name"])

    def test_census_sees_folders_of_files_and_absent_stores(self):
        root = tempfile.mkdtemp()
        try:
            d = os.path.join(root, "var/lib/twinax/data/engine/links")
            os.makedirs(d)
            for n in ("a", "b"):
                with open(os.path.join(d, n + ".json"), "w") as f:
                    f.write("{}")
            c = stores.census(root, "master")
            self.assertEqual(c["links"], {"format": 1, "files": 2})
            self.assertEqual(c["order"], {"format": None, "files": 0})
            self.assertNotIn("console-index", c)
        finally:
            shutil.rmtree(root)

    def test_step_7s_stores_are_known_and_older_code_ignores_them(self):
        root = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(root, "var/lib/twinax/data/engine/day0/9858adcd-0000-4000-8000-000000000001"))
            with open(os.path.join(root, "var/lib/twinax/data/engine/palette-order.json"), "w") as f:
                f.write("{}")
            c = stores.census(root, "master")
            self.assertEqual((c["day0"]["format"], c["palette-order"]["format"]), (1, 1))
            self.assertEqual((stores.BY_NAME["day0"]["older"], stores.BY_NAME["palette-order"]["older"]), ("ignores", "ignores"))
            self.assertEqual(stores.down({}, root, "master"), [])               # a rollback keeps them where they are
        finally:
            shutil.rmtree(root)

    def test_the_table_names_every_store(self):
        t = stores.table()
        for s in stores.STORES:
            self.assertIn(f"| {s['name']} ({s['side']})", t)

    def test_install_puts_kept_files_back_before_the_service_starts(self):
        with open(os.path.join(HERE, "..", "..", "install.sh")) as f:
            sh = f.read()
        self.assertIn("stores.py up --side master", sh)
        self.assertLess(sh.index("stores.py up"), sh.index("systemctl restart twinax"))
        self.assertLess(sh.index("systemctl stop twinax"), sh.index("stores.py up --side master"))   # review 1, item 9


if __name__ == "__main__":
    unittest.main()

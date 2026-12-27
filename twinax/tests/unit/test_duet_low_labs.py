"""The low findings of the final audit in labs, their files and what is kept beside them (Duet B-201 to B-419)."""
import contextlib, io, json, os, socket, sqlite3, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..")]
import own_modules
OWN = own_modules.Own()
with patch.dict(os.environ, TWINAX_CLUSTER_TEST="1"):
    import cluster
with patch("os.makedirs"), patch.object(threading.Thread, "start"):
    import core, auto, engineobj, events, experiments, history, labfile, labpath, labs, labstore, labswap, linkstyle, moveout, offsite, unl
import labyaml
from labyaml import yamlsub
setUpModule, tearDownModule = OWN.done()

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
UNL = """<lab name="{n}" id="{i}" version="1"><topology><nodes>
<node id="1" name="R1" type="vpcs" template="vpcs"><interface id="0" name="eth0" type="ethernet" network_id="1"/></node>
<node id="2" name="R2" type="vpcs" template="vpcs"><interface id="0" name="eth0" type="ethernet" network_id="{b}"/></node>
<node id="3" name="R3" type="vpcs" template="vpcs"><interface id="0" name="eth0" type="ethernet" network_id="{c}"/></node>
</nodes><networks><network id="1" type="bridge" name="n" visibility="0"/></networks></topology></lab>"""


def tree(b=1, c=0, n="a", i=LAB):
    import xml.etree.ElementTree as ET
    return ET.ElementTree(ET.fromstring(UNL.format(n=n, i=i, b=b, c=c)))


class Tmp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name


class Labs(Tmp):
    """A labs folder of its own; the engine's hold on an open lab is not what is asked here."""
    def setUp(self):
        super().setUp()
        self.root, self.data = self.d + "/labs", self.d + "/data"
        os.makedirs(self.root); os.makedirs(self.data)
        for p in (patch.object(core, "LABS", self.root), patch.object(core, "DATA", self.data), patch.object(labs, "need_stopped", lambda p: None),
                  patch.object(labs, "stop_devices", lambda p: None), patch.object(labs, "may_change", lambda u: None),
                  patch.object(labs, "allowed", lambda *a: None), patch.object(labs.engine, "moving", contextlib.nullcontext)):
            p.start(); self.addCleanup(p.stop)

    def lab(self, path, **kw):
        os.makedirs(os.path.dirname(self.root + path), exist_ok=True)
        with open(self.root + path, "w") as f:
            f.write(labstore.text(tree(n=labpath.name(path), **kw)))
        return self.root + path

    def files(self):
        return sorted(os.path.relpath(os.path.join(r, f), self.root) for r, _, fs in os.walk(self.root) for f in fs)

    def c(self, **body):
        return types.SimpleNamespace(user={"username": "a"}, body=body, cookie="", q=body)


class Names(Labs):
    def cut(self, at, fn):
        """fn with the process ended before or after its at-th change of a name."""
        class Cut(BaseException):
            pass
        n = [0]
        def step(real):
            def go(*a, **k):
                n[0] += 1
                if n[0] == at:
                    raise Cut()
                got = real(*a, **k)
                n[0] += 1
                if n[0] == at:
                    raise Cut()
                return got
            return go
        with patch.object(os, "link", step(os.link)), patch.object(os, "remove", step(os.remove)), patch.object(os, "replace", step(os.replace)), \
             patch.object(labs.onewriter, "rename_new", step(labs.onewriter.rename_new)):
            try:
                fn()
                return False
            except Cut:
                return True

    def test_a_cut_anywhere_in_a_rename_a_trash_or_a_restore_leaves_one_lab_and_a_retry_works(self):
        """B-409"""
        for what in ("rename", "trash", "restore"):
            for at in range(1, 40):
                for r, ds, fs in os.walk(self.root):
                    for f in fs:
                        os.unlink(os.path.join(r, f))
                p = self.lab("/F/a.yaml")
                go = {"rename": lambda: labs.move_to(p, "/F", "b"), "trash": lambda: labs.r_trash(self.c(path="/F/a.yaml")),
                      "restore": lambda: labs.r_restore(self.c(path="/Trash/a.yaml"))}[what]
                if what == "restore":
                    labs.r_trash(self.c(path="/F/a.yaml"))
                was_cut = self.cut(at, go)
                left = [f for f in self.files() if labpath.is_lab(f)]
                self.assertEqual(len(left), 1, (what, at, left))
                labs.sweep_temps()
                self.assertEqual(self.files(), left)
                if not was_cut:
                    break
                if os.path.exists(p) == (what != "restore"):
                    go()                                        # not done yet: the same request does it now
                self.assertEqual([f for f in self.files() if labpath.is_lab(f)],
                                 [{"rename": "F/b.yaml", "trash": "Trash/a.yaml", "restore": "F/a.yaml"}[what]], (what, at))
            else:
                self.fail(what)

    def test_a_rename_says_its_name_in_the_file_and_a_refused_one_changes_nothing(self):
        p = self.lab("/a.yaml"); self.lab("/b.yaml", i=LAB[:-1] + "1")
        with self.assertRaises(core.Fail):
            labs.move_to(p, "/", "b")
        def taken(src, dst):                                    # made there after the look
            raise FileExistsError(17, "File exists", dst)
        with patch.object(labs.onewriter, "rename_new", taken), self.assertRaises(core.Fail):
            labs.move_to(p, "/", "c")
        self.assertEqual(labstore.tree(p).getroot().get("name"), "a")
        labs.move_to(p, "/", "c")
        self.assertEqual((self.files(), labstore.tree(self.root + "/c.yaml").getroot().get("name")), (["b.yaml", "c.yaml"], "c"))

    def test_a_lab_that_cannot_be_written_leaves_no_file(self):
        with patch.object(labs.labstore, "text", side_effect=labstore.LabFormatError("nested too deep")):
            for fn in (lambda: labs.install_new(self.root, "x", tree()), lambda: labs.write_lab(self.root + "/x.yaml", tree(), new=True)):
                self.assertRaises(labstore.LabFormatError, fn)
        with patch.object(labs.os, "chmod", side_effect=OSError(28, "No space left on device")):
            self.assertRaises(OSError, labs.install_new, self.root, "x", tree())
        self.assertEqual(self.files(), [])

    def test_only_half_written_labs_are_swept(self):
        keep = [".notes.tmp", "old.tmp", ".lab-exercise", "a.yaml", ".x.part", ".a.yaml.tmp"]
        go = [".a.yaml.twinax-812.tmp", "." + "a" * 32 + ".tmp", ".a.yaml." + "0" * 32 + ".twinax.tmp", ".a.yaml.twinax-restore.tmp",
              ".a.yaml.twx.tmp", ".lab-ab_c1x2y.twinax.tmp"]
        for f in keep + go:
            open(f"{self.root}/{f}", "w").close()
        labs.sweep_temps()
        self.assertEqual(self.files(), sorted(keep))


class Folders(Labs):
    def test_a_folder_with_other_files_stays_and_names_them(self):
        """B-416"""
        os.makedirs(self.root + "/F/clab")
        for f in ("notes.txt", "clab/a.clab.yml", ".a.yaml.twinax-1.tmp"):
            open(f"{self.root}/F/{f}", "w").close()
        with self.assertRaises(core.Fail) as e:
            labs.r_folder_delete(self.c(path="/F"))
        self.assertIn("clab/a.clab.yml, notes.txt", e.exception.msg)
        os.remove(self.root + "/F/notes.txt"); os.remove(self.root + "/F/clab/a.clab.yml")
        labs.r_folder_delete(self.c(path="/F"))
        self.assertFalse(os.path.exists(self.root + "/F"))

    def test_a_comment_behind_the_version_or_the_id_is_no_other_programs_file(self):
        """B-417"""
        p = self.lab("/a.yaml")
        with open(p) as f:
            text = f.read()
        self.assertIn("version: 1\n", text)
        with open(p, "w") as f:
            f.write(text.replace("version: 1\n", "version: 1   # my lab\n").replace(LAB, LAB + "  # its id"))
        self.assertEqual((labpath.foreign(p), labstore.id_of(p)), (False, LAB))
        with open(p, "w") as f:
            f.write("version: 1#x\nservices: {}\n")
        self.assertTrue(labpath.foreign(p))


class Styles(Labs):
    RED = {"color": "#ff0000", "label": "WAN 10 Mbit"}

    def test_a_new_cable_never_takes_a_deleted_ones_look_and_an_undo_gives_it_back(self):
        """B-326"""
        side = self.d + "/side.json"
        L = types.SimpleNamespace(lock=threading.RLock(), tree=tree(), emit=lambda ev, by, prev=None: {**ev, "prev": prev})
        op = lambda key, style: linkstyle.op_link_style(L, {"key": key, "style": style}, {"username": "a"}, "", path_of=lambda *a: side)
        op("network1", self.RED)
        self.assertEqual(json.load(open(side))["link_styles"]["network1"]["ends"], "1:0|2:0")
        got = lambda: linkstyle.migrate(json.load(open(side))["link_styles"], unl.view(L.tree)).get("network1")
        L.tree = tree(b=0)                                      # deleted
        self.assertEqual(got()["label"], "WAN 10 Mbit")
        L.tree = tree(b=0, c=1)                                 # another cable under its number
        self.assertIsNone(got())
        L.tree = tree()                                         # Ctrl+Z
        r = op("network1", {"width": 3})
        self.assertEqual((r["prev"]["style"]["label"], "ends" in r["prev"]["style"], "ends" in r["style"]), ("WAN 10 Mbit", False, False))

    def test_styles_kept_before_get_their_ends_when_the_lab_is_opened(self):
        side = self.d + "/s.json"
        with open(side, "w") as f:
            json.dump({"link_styles": {"network1": self.RED}, "groups": {"a": [1]}}, f)
        self.lab("/a.yaml")
        with patch.object(auto, "lab_file", lambda c: (side, "/a.yaml")):
            self.assertEqual(auto.link_styles(None)["network1"]["ends"], "1:0|2:0")
        with open(side) as f:
            self.assertEqual(json.load(f), {"link_styles": {"network1": {**self.RED, "ends": "1:0|2:0"}}, "groups": {"a": [1]}})

    def test_an_exported_file_holds_the_looks_of_its_own_cables_only(self):
        with patch.object(auto, "LABDIR", self.d), patch.object(labfile, "_workbook", lambda i: None), patch.object(labfile, "_sets", lambda i: None), \
             patch.object(labfile, "_maps", lambda i: None), patch("links.store") as st, patch("day0files.store") as d0:
            st().all.return_value, d0().texts.return_value = {}, None
            with open(f"{self.d}/{LAB}.json", "w") as f:
                json.dump({"link_styles": {"network1": self.RED, "network9": self.RED, "lab": {"shape": "curved"}}}, f)
            out = labfile.beside(LAB, tree().getroot())
            self.assertEqual(out["cables"], {"network1": self.RED, "lab": {"shape": "curved"}})
            os.remove(f"{self.d}/{LAB}.json")
            labfile.put(LAB, tree().getroot(), {"cables": {"lab": {"shape": ""}, "network1": self.RED}})      # B-411 (a): no KeyError
            with open(f"{self.d}/{LAB}.json") as f:
                kept = json.load(f)["link_styles"]
            self.assertEqual((list(kept), kept["network1"]["ends"]), (["network1"], "1:0|2:0"))


class OddFiles(Labs):
    def test_ids_no_lab_has_are_left_out_and_never_an_error(self):
        """B-411 (b, c)"""
        t = tree()
        t.getroot().find(".//node[@id='1']").set("id", "-1")
        v = unl.view(t)
        self.assertEqual(sorted(v["nodes"]), [2, 3])
        engineobj.link_table(v)
        t.getroot().find(".//node[@id='2']").set("id", "9" * 5000)
        self.lab("/a.yaml")
        with patch.object(core, "lab_paths", lambda ids: {LAB: "/a.yaml"}):
            self.assertEqual(labs.same_devices(LAB, t), [3])

    def test_anchors_aliases_and_tags_in_braces_are_refused_as_outside_them(self):
        """B-418"""
        for bad in ("{id: 0, n: *lan}", "{id: !!str 1}", "{&x id: 1}", "[a, *b]", "{a: @b}", "{a: `b}", "{!t a: 1}"):
            with self.assertRaises(yamlsub.YamlError, msg=bad) as e:
                yamlsub.loads(f"a: 1\nx: {bad}\n")
            self.assertIn("line 2", str(e.exception))
        self.assertEqual(yamlsub.loads("x: {a: \"*b\", c: d*e, f: 'x&y'}\n"), {"x": {"a": "*b", "c": "d*e", "f": "x&y"}})
        self.assertEqual(yamlsub.loads("n: &lan 5\nx: {a: *lan}\n", anchors=True)["x"], {"a": 5})


class Outside(unittest.TestCase):
    def test_every_way_vpcs_writes_its_address(self):
        """B-414"""
        for line, want in (("ip 10.0.0.1/25 10.0.0.2", "25 .2"), ("ip 10.0.0.1 255.255.255.0", "24"), ("ip 10.0.0.1 255.255.254.0 10.0.0.254", "23 .254"),
                           ("ip 10.0.0.1 10.0.0.254 255.255.254.0", "23 .254"), ("ip 10.0.0.1 26 10.0.0.254", "26 .254"), ("ip 10.0.0.1 10.0.0.254 26", "26 .254"),
                           ("ip 10.0.0.1", "24")):
            size, _, gw = want.partition(" ")
            self.assertEqual(moveout.vpcs_lines("set pcname a\n" + line + "\n", "eth1"),
                             ([f"ip addr add 10.0.0.1/{size} dev eth1"] + ([f"ip route replace default via 10.0.0{gw}"] if gw else []), []), line)
        self.assertEqual(moveout.vpcs_lines("ip dhcp\nip 10.0.0.1 255.0.255.0\n", "eth1"), ([], ["ip dhcp", "ip 10.0.0.1 255.0.255.0"]))

    def test_a_ping_of_the_documentations_size_is_taken_and_waited_for(self):
        """B-313"""
        e = experiments.clean_probe({"kind": "ping", "node": 1, "target": "10.0.0.2", "count": 200}, {"1": {}})
        waited = []
        be = types.SimpleNamespace(attrs=lambda n: {"type": "vpcs", "template": "vpcs"}, running=lambda n: True, name=lambda n: "PC",
                                   exec=lambda n, cmd, wait: (waited.append(wait), "84 bytes from 10.0.0.2 icmp_seq=1 ttl=64 time=1 ms\n" * 200)[1])
        experiments._ping(e, be)
        self.assertGreaterEqual(waited[0], 400)
        self.assertRaises(core.Fail, experiments.clean_probe, {"kind": "ping", "node": 1, "target": "10.0.0.2", "count": 201}, {"1": {}})


class History(Tmp):
    def test_a_damaged_file_is_set_aside_and_the_alarms_go_on(self):
        """B-415"""
        for mod, name in ((history, "history"), (events, "events")):
            p, heard = f"{self.d}/{name}.sqlite", []
            with open(p, "wb") as f:
                f.write(b"\0garbage" * 4096)
            if mod is history:
                with patch.object(history, "twinax_rows", lambda now, d: [(now, "", LAB, 1, 5.0, 10.0, 0, 0, {})]), patch.object(history, "SAMPLE_HOOKS", [heard.append]):
                    history.sample_round(p, now=100.0)
                    history.sample_round(p, now=115.0)
                self.assertEqual((len(heard), len(history.read_points(p, LAB, 1, 0))), (2, 1))
            else:
                self.assertRaises(sqlite3.DatabaseError, events.write_batch, p, [(1.0, LAB, "a", "start", 1, None, {})])
                events.write_batch(p, [(1.0, LAB, "a", "start", 1, None, {})])
            self.assertTrue(os.path.exists(p + ".damaged"))

    def test_a_full_disk_sets_nothing_aside(self):
        p, heard = f"{self.d}/h.sqlite", []
        class Full:
            def __enter__(s): raise sqlite3.OperationalError("database or disk is full")
            def __exit__(s, *a): return False
        with patch.object(history, "twinax_rows", lambda now, d: []), patch.object(history, "SAMPLE_HOOKS", [heard.append]):
            history.sample_round(p, now=1.0)
            with patch.object(history, "database", lambda path: Full()):
                history.sample_round(p, now=2.0)
        self.assertEqual((len(heard), os.listdir(self.d).count("h.sqlite.damaged")), (2, 0))


class Server(Labs):
    def test_a_closed_forward_gives_its_port_back_at_once(self):
        """B-201"""
        s = socket.create_server(("127.0.0.1", 0))
        port = s.getsockname()[1]
        core.forwards[port] = f = {"sock": s, "client": "127.0.0.1", "target": ("127.0.0.1", 9), "last": 0}
        waiter = threading.Thread(target=core.relay, args=(port,), daemon=True)
        waiter.start()
        time.sleep(0.2)
        core.web_close(port)
        waiter.join(2)
        self.assertFalse(waiter.is_alive())
        socket.create_server(("127.0.0.1", port)).close()

    def test_the_versions_and_the_backup_page_answer_without_an_ssh_client(self):
        """B-208"""
        self.lab("/a.yaml")
        with patch.object(core.shutil, "which", lambda n, *a, **k: None if n.startswith("ssh") else "/usr/bin/" + n), \
             patch.object(auto, "GITROOT", self.d + "/git"), patch.object(auto, "KEY", self.d + "/git/key"), patch.object(auto, "gh_state", lambda: {}), \
             patch.object(auto, "lab_file", lambda c: (self.d + "/s.json", "/a.yaml")), patch.object(auto, "lab_uuid", lambda *a: LAB), \
             patch.object(offsite, "DIR", self.d + "/off"), patch.object(offsite, "KEY", self.d + "/off/key"), patch.object(core, "need_admin", lambda u: None):
            r = auto.git_remote_get(self.c())
            self.assertEqual(r["public_key"], "")
            self.assertIn("ssh-keygen, which is not installed", r["key_error"])
            o = offsite.o_status(self.c())
            self.assertEqual((o["public_key"], "not installed" in o["key_error"]), ("", True))

    def test_a_body_too_large_is_read_so_the_sentence_arrives(self):
        """B-209"""
        a, b = socket.socketpair()
        h = types.SimpleNamespace(connection=b, rfile=b.makefile("rb", 0), close_connection=False)
        sent = []
        def send():
            a.sendall(b"x" * (20 << 20)); sent.append(1)
        t = threading.Thread(target=send, daemon=True); t.start()
        core.H.drop_body(h, 20 << 20)
        t.join(5)
        self.assertEqual((sent, h.close_connection), ([1], True))
        a.close(); b.close()
        self.assertGreater(core.IMPORT_MAX, 200 << 20)


if __name__ == "__main__":
    unittest.main()

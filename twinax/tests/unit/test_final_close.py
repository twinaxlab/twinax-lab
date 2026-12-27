"""Final audit, 12-26: the medium and low findings closed last, one test each (the finding's id is in its name or its text)."""
import io, json, os, re, shutil, subprocess, sys, tarfile, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path[:0] = [os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "agent"), HERE]
from test_remote_capture import LAB, load_core
from test_store_import import Ctx, store
from test_day0 import cable, day0, lab, node


class Families(unittest.TestCase):
    """student D-12, D-17: these were 'not known' to the checks, the first config and the move of unsaved settings."""
    def test_every_ios_xe_and_the_older_asa_are_known(self):
        import carry
        from test_checks import checks
        for t, k in (("c8000v", "ios"), ("cat9kv", "ios"), ("cat9kvq200", "ios"), ("cat9kvuadp", "ios"), ("asa", "asa"), ("asav", "asa")):
            self.assertEqual(carry.kind_of(t), k, t)
            self.assertEqual(checks.family_of({"template": t, "type": "qemu"}), "ios", t)       # ping's own words

    def test_first_configs(self):
        nodes = [node(1, "R", "c8000v", {1: ("Gi2", 1)}), node(2, "S", "cat9kv", {0: ("G0/0", 2), 3: ("G1/0/3", 1)}), node(3, "FW", "asa", {0: ("eth0", 2)})]
        texts = {f["node"]: f["config"] for f in day0.plan(lab(nodes, [cable(1), cable(2)]), addressing=True)["devices"]}
        self.assertIn("interface GigabitEthernet2\n", texts[1])
        self.assertIn("interface GigabitEthernet0/0\n", texts[2]); self.assertIn("interface GigabitEthernet1/0/3\n", texts[2])
        self.assertNotIn(3, texts)          # what the 8.4 ASA calls its ports was never seen: no config on a guessed one

    def test_a_port_with_no_type_is_an_ethernet_port(self):
        """student D-07."""
        n = [node(1, "R", "vios", {0: ("Gi0/0", 1)}), node(2, "R2", "vios", {0: ("Gi0/0", 1)})]
        for one in n:
            for i in (one["interfaces"].values() if isinstance(one["interfaces"], dict) else one["interfaces"]):
                i["type"] = None
        self.assertTrue(day0.plan(lab(n, [cable(1)]), addressing=True)["rows"])


class Types(unittest.TestCase):
    def test_where_the_picker_files_them(self):
        """student D-18, D-20."""
        import devtypes
        t = store.templates()
        for name, cat in (("firepower", "Firewalls"), ("firepower6", "Firewalls"), ("cumulus", "Switches")):
            self.assertEqual(store.category_of(t[name], name), cat, name)

    def test_no_device_type_of_its_own_for_a_container(self):
        """student D-21: it was made and never listed."""
        with patch.object(store, "_write_custom", lambda *a, **k: self.fail("written")):
            for call, body in ((store.templates_add, {"name": "myctr", "base": "docker"}),
                               (store.templates_import, {"name": "myctr", "yaml": "type: docker\nname: X\ndescription: My box\n"})):
                with self.assertRaises(store.Fail) as e:
                    call(Ctx(body))
                self.assertIn("add the Docker device", str(getattr(e.exception, "msg", e.exception)))


class Addresses(unittest.TestCase):
    def test_each_address_has_its_own_time(self):
        """codex B-004: a port given a new address showed the old one as just seen."""
        import test_addrs as A
        with tempfile.TemporaryDirectory():
            t = A.addrs.Learner()
            t.feed(A.TAP, 0, A.arp(A.DEV, "10.0.1.2"), 100.0); t.feed(A.TAP, 0, A.arp(A.DEV, "10.0.1.9"), 500.0)
            one = next(iter(next(iter(t.taps.values()))["ipv4"].items()))
            view = [i for n in t.view(A.LAB).values() for i in n.values()][0]
        self.assertEqual((one, view["at"]), (("10.0.1.2", 100.0), {"10.0.1.2": 100.0, "10.0.1.9": 500.0}))


from test_auto_secrets import auto, core as auto_core
import test_lab_delete as D
from test_offsite import offsite
from test_configsets import FakeFail, configsets


class History(unittest.TestCase):
    """opus-a B-05."""
    def test_two_devices_of_one_name_keep_a_config_each(self):
        nodes = {"1": {"name": "R1"}, "2": {"name": "R1"}, "3": {"name": "R1-2"}, "4": {"name": "SW"}}
        got = auto.cfg_names(nodes)
        self.assertEqual((len(set(got.values())), got["3"], got["4"]), (4, "R1-2.cfg", "SW.cfg"))

    def test_a_lock_a_power_cut_left_never_stops_the_next_commit(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(d + "/r/.git")
            lock = d + "/r/.git/index.lock"
            lf = types.SimpleNamespace(text=lambda p: "x")
            for age, stays in ((0, True), (4000, False)):       # a commit under way keeps its own
                open(lock, "w").close(); os.utime(lock, (time.time() - age,) * 2)
                with patch.object(auto, "repo_for", lambda i: d + "/r"), patch.dict(sys.modules, {"labfile": lf}), \
                        patch.object(auto, "lab_nodes", lambda lab: {}), patch.object(auto, "git", lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="", stderr="")):
                    try:
                        auto.commit_lab("i", "/l.yaml", None, None)
                    except Exception:
                        pass                                     # what comes after the lock is not this test's
                self.assertEqual(os.path.exists(lock), stays, age)


class Trash(D.Delete):
    """opus-a C-04, B-21; opus-b B-07, B-09, B-15 (the class's own tests run again with it: harmless)."""
    def bad(self, name="bad.yaml"):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write("version: 1\nlab: [\n")

    def test_a_damaged_lab_goes_to_the_trash_comes_back_and_goes_for_good(self):
        self.bad()
        self.core.lab_paths = lambda *a: {}
        self.assertEqual(self.labs.r_trash(self.c(path="/bad.yaml")), {"path": "/Trash/bad.yaml"})
        self.assertEqual(self.ctl.calls, [])                    # nobody can say which devices are its own
        self.assertEqual(self.labs.r_restore(self.c(path="/Trash/bad.yaml")), {"path": "/bad.yaml"})
        self.labs.r_trash(self.c(path="/bad.yaml"))
        self.bad()
        self.assertEqual(self.labs.r_trash(self.c(path="/bad.yaml")), {"path": "/Trash/bad-2.yaml"})     # never over the first
        self.assertEqual(sorted(self.labs.r_empty_trash(self.c())["deleted"]), ["bad-2.yaml", "bad.yaml"])
        self.assertEqual(self.labs.origins(), {})

    def test_a_damaged_labs_devices_stop_when_the_last_look_knew_it(self):
        """The review before 0.5.11: its devices ran on, in no lab on the screen."""
        self.bad()
        known = self.core._labids["map"]
        known[D.LAB] = "/bad.yaml"
        self.core.lab_paths = lambda *a: known
        self.labs.id_elsewhere = lambda lab_id, p: False
        self.assertEqual(self.labs.r_trash(self.c(path="/bad.yaml")), {"path": "/Trash/bad.yaml"})
        self.assertIn(D.LAB, str(self.ctl.calls))
        self.assertEqual(known, {D.LAB: "/Trash/bad.yaml"})      # still a lab that exists: its disks are not swept
        self.labs.r_restore(self.c(path="/Trash/bad.yaml"))
        self.assertEqual(known, {D.LAB: "/bad.yaml"})

    def test_a_damaged_lab_stays_where_it_was_when_its_way_back_cannot_be_kept(self):
        """The second reader, 12-27: on a full disk it was in the Trash with no way back, and its id lost at the next look."""
        self.bad()
        known = self.core._labids["map"]
        known[D.LAB] = "/bad.yaml"
        self.core.lab_paths = lambda *a: known
        self.labs.id_elsewhere = lambda lab_id, p: False
        with patch.object(self.labs, "save_origins", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            self.labs.r_trash(self.c(path="/bad.yaml"))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "bad.yaml")))
        self.assertEqual(known, {D.LAB: "/bad.yaml"})
        self.assertEqual(self.labs.r_trash(self.c(path="/bad.yaml")), {"path": "/Trash/bad.yaml"})      # with room again

    def test_what_a_deleted_lab_leaves_goes_with_it_and_only_its_own(self):
        other = "11111111-2222-3333-4444-555555555555"
        self.core.lab_paths = lambda *a: {}
        for i in (D.LAB, other):
            for d in ("topomaps", "snapshots", "configsets", "git"):
                os.makedirs(os.path.join(self.dir, d, i)); open(os.path.join(self.dir, d, i, "x"), "w").close()
            os.makedirs(os.path.join(self.dir, "web"), exist_ok=True); open(os.path.join(self.dir, "web", i + ".json"), "w").close()
        self.labs.forget_lab(D.LAB)
        for d in ("topomaps", "snapshots", "configsets", "git"):
            self.assertEqual(os.listdir(os.path.join(self.dir, d)), [other])
        self.assertEqual(os.listdir(os.path.join(self.dir, "web")), [other + ".json"])

    def test_a_lab_with_a_long_name_is_cloned(self):
        long = "L" * 60
        with patch.object(self.labs, "need_lab_file", lambda p: os.path.join(self.dir, long + ".yaml")), patch.object(self.labs, "allowed", lambda *a: None), \
                patch.object(self.labs.engine, "get", lambda p: types.SimpleNamespace(flush=lambda: None)), \
                patch.object(self.labs, "free_name", lambda folder, base: (_ for _ in ()).throw(KeyError(base))):
            with self.assertRaises(KeyError) as e:
                self.labs.r_clone(self.c(path="/x.yaml"))
        self.assertEqual(e.exception.args[0], "L" * 55 + "-copy")


class Offsite(unittest.TestCase):
    def run_tick(self, cfg, now):
        ran = []
        with patch.object(offsite, "config", lambda: cfg), patch.object(offsite, "run_job", lambda c, due=None: ran.append(due)), \
                patch.object(offsite.time, "time", lambda: now), patch.object(offsite.time, "localtime", lambda *a: LT(now)):
            offsite.tick()
        return ran

    def test_a_late_evening_copy_is_tried_again_after_midnight(self):
        """opus-a B-15."""
        due = time.mktime((2026, 12, 20, 23, 45, 0, 0, 0, -1)); now = due + 1900
        cfg = {"daily_at": "23:45", "target": "x", "last": due - 86400, "retry": {"due": due, "tries": 1, "at": due + 1800}}
        self.assertEqual(self.run_tick(cfg, now), [due])
        self.assertEqual(self.run_tick({**cfg, "retry": {**cfg["retry"], "tries": 99}}, now), [])     # used up: tomorrow's
        self.assertEqual(self.run_tick({**cfg, "retry": {**cfg["retry"], "due": due - 5 * 86400}}, now), [])

    def test_a_full_disk_never_leaves_the_copy_running(self):
        """opus-b B-13."""
        def full(cfg): raise OSError(28, "No space left on device")
        st = {"job": None}
        with patch.object(offsite, "state", st), patch.object(offsite, "save", full), patch.object(offsite, "config", dict), patch.object(offsite, "backup_run", lambda c: {}):
            offsite.run_job({})
            for _ in range(100):
                if not st["job"]: break
                time.sleep(0.02)
            self.assertIsNone(st["job"])
            self.assertGreater(st["hold"], time.time())


LT = time.localtime


class Sets(unittest.TestCase):
    def test_the_lists_of_other_labs_answer_while_one_is_read(self):
        """opus-b B-25."""
        lab = "12345678-1234-1234-1234-123456789abc"
        free = []
        def read(lab, user):
            t = threading.Thread(target=lambda: free.append(configsets.lock.acquire(timeout=0.2) and (configsets.lock.release() or True))); t.start(); t.join()
            return {"results": []}
        with tempfile.TemporaryDirectory() as d, patch.object(configsets, "ROOT", d), patch.object(configsets, "eve_data", lambda *a: {}), \
                patch.object(configsets.core, "read_running", read, create=True):
            configsets.save(types.SimpleNamespace(user={"lab": lab, "role": "admin", "username": "u"}, cookie="", body={"name": "s", "export": True}))
        self.assertEqual(free, [True])

    def test_one_folder_whatever_the_case_of_the_labs_id(self):
        """opus-a B-08."""
        core, up = load_core(), "9858ADCD-4628-4DF5-A179-9106E3C27500"
        with tempfile.TemporaryDirectory() as d, patch.object(core, "SETDIR", d), patch.object(core, "lab_uuid", lambda *a: up):
            self.assertEqual(core.set_dir("/x", ""), f"{d}/{up.lower()}")
            os.makedirs(f"{d}/{up}"); open(f"{d}/{up}/old.json", "w").close(); open(f"{d}/{up}/both.json", "w").close(); open(f"{d}/{up.lower()}/both.json", "w").write("app")
            core.one_case(d); core.one_case(d)
            self.assertEqual((sorted(os.listdir(f"{d}/{up.lower()}")), os.listdir(f"{d}/{up}")), (["both.json", "old.json"], ["both.json"]))
            self.assertEqual(open(f"{d}/{up.lower()}/both.json").read(), "app")


class OlderVersions(unittest.TestCase):
    def restored(self, then, files, now):
        """{device number: the config put there} and the files left out, of a version with these devices and files."""
        put = {}
        git = lambda repo, *a, **k: types.SimpleNamespace(stdout="".join(f"configs/{f}\n" for f in sorted(files)) if a[0] == "ls-tree" else a[1].rsplit("/", 1)[1], returncode=0)
        node = lambda name, t="iol": {"name": name, "template": t}
        with patch.object(auto, "git_repo", lambda c: ("d", "p", "/v.yaml")), patch.object(auto, "git", git), \
                patch.object(auto, "commit_nodes", lambda repo, h: {n: node(*v) for n, v in then.items()}), \
                patch.object(auto, "lab_nodes", lambda lab: {n: node(*v) for n, v in now.items()}), \
                patch.object(auto, "eve", lambda p, ck, m, b: ("data" in b and put.setdefault(p.rsplit("/", 1)[1], []).append(b["data"])) or {"status": "success"}):
            r = auto.git_restore(types.SimpleNamespace(body={"commit": "a" * 40}, cookie="x"))
        return put, r["no_device"]

    def test_a_config_never_goes_to_a_device_the_version_knows_by_another_name(self):
        """The review before 0.5.10: 3 "R1" was deleted and 5 "A5" renamed "R1": 5 ended with the deleted device's config."""
        self.assertEqual(self.restored({"3": ("R1",), "5": ("A5",)}, ["A5.cfg", "R1.cfg"], {"5": ("R1",)}), ({"5": ["A5.cfg"]}, ["R1.cfg"]))
        self.assertEqual(self.restored({"3": ("R1",), "5": ("A5",)}, ["R1.cfg"], {"5": ("R1",)}), ({}, ["R1.cfg"]))
        # two R1 in an older version, one file: the last one's, which is gone
        self.assertEqual(self.restored({"1": ("R1",), "3": ("R1",)}, ["R1.cfg"], {"1": ("R1",)}), ({}, ["R1.cfg"]))
        # made again since (a new number), replaced by another type, and a version whose lab cannot be read: by name
        self.assertEqual(self.restored({"3": ("R1",)}, ["R1.cfg"], {"7": ("R1",)}), ({"7": ["R1.cfg"]}, []))
        self.assertEqual(self.restored({"3": ("R1",)}, ["R1.cfg"], {"3": ("R1", "vios")}), ({"3": ["R1.cfg"]}, []))
        self.assertEqual(self.restored({}, ["R1.cfg"], {"3": ("R1",)}), ({"3": ["R1.cfg"]}, []))

    def test_a_version_gives_each_config_to_the_device_it_had_then(self):
        """Second reader 12-26, 6: a second R1 came after the version (or the other one went): "Restored 0 configs", no reason."""
        import labstore
        row = lambda i, n, t="iol": f'<node id="{i}" name="{n}" type="iol" template="{t}" image="x" ethernet="1" serial="0" left="1" top="1" icon="R.png" config="0"/>'
        doc = f'<?xml version="1.0" encoding="UTF-8"?>\n<lab name="v" id="{LAB}" version="1"><topology><nodes>{row(1, "R1")}{row(2, "GONE")}{row(4, "SW")}</nodes></topology></lab>'
        put = []
        with tempfile.TemporaryDirectory() as d:
            run = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True, text=True).stdout
            run("init", "-q"); os.mkdir(d + "/configs")
            with open(d + "/lab.yaml", "w") as f:
                f.write(labstore.parse(doc.encode(), "x").to_yaml())
            for n in ("R1", "GONE", "SW"):
                with open(f"{d}/configs/{n}.cfg", "w") as f:
                    f.write("hostname " + n)
            run("add", "-A"); run("commit", "-qm", "v"); h = run("rev-parse", "HEAD").strip()
            now = {"1": {"name": "R1", "template": "iol"}, "3": {"name": "R1", "template": "iol"}, "4": {"name": "SW-renamed", "template": "iol"}}
            c = types.SimpleNamespace(body={"commit": h}, cookie="x")
            with patch.object(auto, "git_repo", lambda c: (d, "p", "/v.yaml")), patch.object(auto, "lab_nodes", lambda lab: now), \
                 patch.object(auto, "git", lambda repo, *a, **k: subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True)), \
                 patch.object(auto, "eve", lambda p, ck, m, b: put.append((p, b)) or {"status": "success"}):
                r = auto.git_restore(c)
                self.assertEqual(auto.commit_nodes(d, "0" * 40), {})                  # nothing there to read
        self.assertEqual((sorted(r["restored"]), r["no_device"]), (["R1", "SW-renamed"], ["GONE.cfg"]))
        self.assertIn(("/api/labs/v.yaml/configs/1", {"data": "hostname R1"}), put)


class Small(unittest.TestCase):
    def test_a_snapshot_is_never_named_by_a_number(self):
        """opus-a B-20: `qemu-img snapshot -a 2` took the disk's second snapshot, not the one called 2 (seen on qemu-img 11.1.3)."""
        import re
        text = open(os.path.join(HERE, "..", "..", "snapshots.py")).read()
        a = text.index("def check_name("); ns = {"NAME_OK": re.compile(r"[A-Za-z0-9_-]{1,40}"), "Fail": lambda code, msg: ValueError(msg)}
        exec(text[a:text.index("\n\n\n", a)], ns)
        self.assertEqual(ns["check_name"]("v2"), "v2")
        with self.assertRaisesRegex(ValueError, "put a letter in it"):
            ns["check_name"]("2")
        self.assertEqual(ns["check_name"]("2", new=False), "2")                # one taken before the rule can be restored and deleted
        self.assertEqual(text.count('check_name(c.body.get("name"), new=False)'), 2)

    @unittest.skipUnless(shutil.which("qemu-img"), "no qemu-img")
    def test_an_older_snapshot_named_by_a_number_is_found_by_its_own(self):
        """Second reader 12-26, 3, on the real qemu-img: `-a 2` restores the second one, whatever it is called."""
        text = open(os.path.join(HERE, "..", "..", "snapshots.py")).read()
        a = text.index("def holds_snapshot("); ns = {"subprocess": subprocess, "qemu_img": lambda agent: "qemu-img"}
        exec(text[a:text.index("\n\n\n", a)], ns)
        with tempfile.TemporaryDirectory() as d:
            f = d + "/x.qcow2"
            for cmd in (["create", "-q", "-f", "qcow2", f, "1M"], ["snapshot", "-c", "2", f], ["snapshot", "-c", "b", f]):
                subprocess.run(["qemu-img", *cmd], check=True)
            os.rename(f, f := d + "/x,y.qcow2")
            real = subprocess.run
            def as_8_2(cmd, **kw):                         # the distribution's own (Duet V-31): it has no -f here
                return types.SimpleNamespace(returncode=1, stdout="", stderr="unrecognized option '-f'") if "-f" in cmd else real(cmd, **kw)
            with patch.object(subprocess, "run", as_8_2):
                self.assertEqual([ns["holds_snapshot"](False, f, n) for n in ("2", "b", "1")], ["1", "2", False])
            open(d + "/raw", "wb").write(bytes(4096))
            self.assertIsNone(ns["holds_snapshot"](False, d + "/raw", "2"))

    def test_the_128t_can_be_uploaded(self):
        """opus-b B-18."""
        with patch.object(store, "_image_dir", lambda kind, name: "/i/" + name):
            self.assertTrue(store.upload_destination("qemu", "128T", "5.1", "disk.qcow2").startswith("/i/128T-5.1/"))

    def test_logs_of_a_report(self):
        """agy E-03, E-15."""
        import gzip, l6g_logrotate, l6g_sysinfo
        with tempfile.TemporaryDirectory() as d:
            with gzip.open(d + "/a.log.gz", "wt") as f: f.write("one\ntwo\n")
            self.assertEqual(l6g_sysinfo.tail_file(d + "/a.log.gz"), "one\ntwo")
            open(d + "/b.log", "w").write("x" * 100)
            def full(*a): raise OSError(28, "No space left on device")
            with patch.object(l6g_logrotate.shutil, "copyfileobj", full), self.assertRaises(OSError):
                l6g_logrotate._gzip(d + "/b.log")
            self.assertEqual(sorted(os.listdir(d)), ["a.log.gz", "b.log"])

    def test_a_page_opened_at_an_ipv6_address(self):
        """opus-b B-32."""
        import socket
        from test_gconsole import gconsole
        s = gconsole.listen_on("0.0.0.0", 0)
        try:
            with socket.create_connection(("127.0.0.1", s.getsockname()[1]), 3):
                a = s.accept()[1][0]
            self.assertEqual(a.removeprefix("::ffff:"), "127.0.0.1")
        finally:
            s.close()
        h = types.SimpleNamespace(headers={"Host": "[fd00::5]:8443"})
        self.assertEqual(gconsole._server_name(h), "[fd00::5]")
        text = open(os.path.join(HERE, "..", "..", "web.py")).read()
        self.assertEqual(text.count("host = page_host(c)"), 4)

    def test_a_piece_sent_again_is_taken_once(self):
        """opus-b C-17: its answer was lost, or a full disk cut it."""
        import onewriter
        with tempfile.TemporaryDirectory() as d:
            p = d + "/f"
            self.assertEqual([onewriter.put_piece(p, 0, b"abcd"), onewriter.put_piece(p, 0, b"abcd"), onewriter.put_piece(p, 4, b"efgh")], [4, 4, 8])
            with open(p, "r+b") as f: f.truncate(6)              # the disk was full half way
            self.assertEqual(onewriter.put_piece(p, 4, b"efgh"), 8)
            for at, data in ((0, b"abcd"), (5, b"xxxx"), (9, b"z"), (-1, b"a")):
                with self.assertRaises(onewriter.Elsewhere): onewriter.put_piece(p, at, data)
            self.assertEqual(open(p, "rb").read(), b"abcdefgh")

    def test_a_network_name_is_kept_as_given(self):
        """opus-a B-11: each export and import of `R&D` added one more `amp;`."""
        import test_eveapi_labdoc as E
        d = E.doc()
        _, nid = d.add_network({"type": "bridge", "name": "R&D"})
        self.assertEqual((d._net_el(nid).get("name"), d.networks()[nid]["name"]), ("R&D", "R&amp;D"))
        d.edit_network({"id": nid, "name": "A&B"})
        self.assertEqual((d._net_el(nid).get("name"), d.networks()[nid]["name"]), ("A&B", "A&amp;B"))

    def test_a_virtualbox_disk_of_an_odd_size(self):
        """agy E-22, E-23: a block past the disk's end crashed it; a cut one went out as zeros; the half file stayed."""
        import struct, l6g_vmdisk as vm
        with tempfile.TemporaryDirectory() as d:
            head = {"type": 1, "off_blocks": 0, "off_data": 16, "size": 100, "block": 64, "extra": 0, "blocks": 4, "uuid": "a", "parent": "b"}
            for body, ok in ((b"A" * 256, True), (b"A" * 70, False)):
                with open(d + "/v", "wb") as f:
                    f.write(struct.pack("<4I", 0, 1, 2, 3) + body)
                with patch.object(vm, "vdi_header", lambda f: head):
                    if ok:
                        vm.flatten_vdi([d + "/v"], d + "/o"); self.assertEqual(open(d + "/o", "rb").read(), b"A" * 100)
                        os.remove(d + "/o")
                    else:
                        with patch.object(vm, "_magic_format", lambda b: "vdi"), self.assertRaises(vm.Bad):
                            vm.convert_disk([d + "/v", d + "/v"], d + "/out.qcow2")
            self.assertEqual([n for n in os.listdir(d) if n != "v"], [])

    def test_two_loads_at_once_have_a_folder_each(self):
        """opus-a B-17, opus-b B-28."""
        import registry
        seen = []
        with tempfile.TemporaryDirectory() as d:
            s = registry.Store(d)
            def stop(*a, **k):
                seen.extend(n for n in os.listdir(d) if n.startswith(".load-")); raise registry.RegistryError("x")
            os.makedirs(f"{d}/.load-{os.getpid()}-other"); os.makedirs(d + "/.load-999999999-dead"); os.makedirs(d + "/.load-999999998"); open(d + "/none.tar", "w").close()
            with patch.object(registry.tarfile, "open", stop):
                for _ in range(2):
                    try: s.load(d + "/none.tar")
                    except Exception: pass
            self.assertEqual(len(set(seen)), 3)                  # the other build's, and one of its own each time
            self.assertEqual([n for n in os.listdir(d) if n.startswith(".load-")], [f".load-{os.getpid()}-other"])


import test_add_node as N
import test_movein_gns3lab as G


class Copy(N.AddNode):
    """opus-a A-09."""
    def test_a_copy_has_the_devices_own_settings_but_not_its_identity(self):
        _, nodes = self.add(template="iol"); nid = max(nodes)
        self.lab.apply({"op": "set_node", "id": nid, "attrs": {"serial": 3, "nvram": 256, "delay": 7}}, "u")
        _, nodes = self.add(template="viosl2"); q = max(nodes)
        self.lab.apply({"op": "set_node", "id": q, "attrs": {"console": "vnc", "qemu_options": "-machine q35", "firstmac": "50:00:00:01:00:00"}}, "u")
        with patch.object(N.live.core, "eve", self.eve, create=True), patch.object(N.live, "need_lab", lambda u: "/x.yaml"), \
                patch("day0files.store", lambda: types.SimpleNamespace(copy_node=lambda *a: None)):
            a = N.live.duplicate(self.lab, {"node": nid}, self.user, "c")["op"]["ids"][0]
            b = N.live.duplicate(self.lab, {"node": q}, self.user, "c")["op"]["ids"][0]
        n = N.unl.view(self.lab.tree)["nodes"]
        self.assertEqual([str(n[a][k]) for k in ("serial", "nvram", "delay")], ["3", "256", "7"])
        self.assertEqual((n[b]["console"], n[b]["qemu_options"]), ("vnc", "-machine q35"))
        self.assertNotEqual(n[b]["uuid"], n[q]["uuid"]); self.assertNotEqual(n[b]["firstmac"], "50:00:00:01:00:00")


class Agent(unittest.TestCase):
    def test_a_bridge_left_dark_is_finished(self):
        """opus-a A-04."""
        import net
        for flags, done in (("0x1003", False), ("0x1002", True)):
            ran = []
            with tempfile.TemporaryDirectory() as d:
                os.makedirs(d + "/nb7"); open(d + "/nb7/flags", "w").write(flags)
                n = net.Net(lambda c: ran.append(c) or (0, "")); n.SYS_NET = d
                with patch.object(net.linkend, "no_ipv6", lambda *a: True), patch.object(net.linkend, "no_host_arp", lambda *a: True):
                    self.assertTrue(n.ensure_bridge("nb7", existing={"nb7"}))
            self.assertEqual(["ip", "link", "set", "dev", "nb7", "up"] in ran, done)
            self.assertEqual(any("group_fwd_mask" in str(c) for c in ran), done)

    def test_a_cut_certificate_is_made_again_and_a_good_one_kept(self):
        """opus-a A-05, opus-b A-04."""
        import pairing
        with tempfile.TemporaryDirectory() as d:
            cert, key = pairing.ensure_cert(d); first = open(cert).read()
            pairing.ensure_cert(d); self.assertEqual(open(cert).read(), first)
            for p in (cert, key):
                open(p, "w").close()
                pairing.ensure_cert(d)
                self.assertTrue(pairing._loads(cert, key))
            self.assertEqual((sorted(os.listdir(d)), os.stat(key).st_mode & 0o777), (["listen.key", "listen.pem"], 0o600))


class Packages(unittest.TestCase):
    def test_what_a_removal_switched_off_comes_back(self):
        """opus-a E-01, agy E-05, E-07, E-11."""
        root = os.path.join(HERE, "..", "..", "..")
        self.assertNotIn("systemctl start twinax-agent.service", open(root + "/tools/build-master/postinst").read())
        self.assertIn("systemctl disable --now twinax-agent-down.service", open(root + "/twinax/agent/debian/prerm").read())
        for f in ("build-desktop.sh", "build-agent-rpm.sh", "build-master-rpm.sh"):
            self.assertIn("%define _buildhost twinax", open(f"{root}/tools/{f}").read(), f)


class MoveIn(unittest.TestCase):
    def test_a_layer_entry_that_cannot_be_read(self):
        """agy E-25."""
        from movein import copystep
        with tempfile.TemporaryDirectory() as d, patch.object(copystep.os, "lstat", lambda p: (_ for _ in ()).throw(OSError(5, "I/O"))):
            self.assertEqual(len(copystep._layer_marks(d)), 64)

    def test_an_unreadable_file_among_the_labs(self):
        """agy E-29."""
        from movein import eve
        def no(*a): raise PermissionError(13, "no")
        self.assertTrue(eve.is_lab(types.SimpleNamespace(read_bytes=no), "/labs/a.yaml"))
        self.assertFalse(eve.is_lab(types.SimpleNamespace(read_bytes=no), "/labs/a.txt"))

    def test_paths_named_two_ways_are_one(self):
        """agy E-27, E-28."""
        from movein import common, gns3
        with tempfile.TemporaryDirectory() as d:
            for v in ("2.2", "3.0"):
                os.makedirs(f"{d}/home/a/.config/GNS3/{v}")
                open(f"{d}/home/a/.config/GNS3/{v}/gns3_server.conf", "w").write("[Server]\nprojects_path = /home/a/GNS3/projects/\nimages_path = /home/a/GNS3/images/\n")
            os.makedirs(d + "/home/a/GNS3/projects/p"); os.makedirs(d + "/home/a/GNS3/images/QEMU")
            open(d + "/home/a/GNS3/projects/p/lab1.gns3", "w").write('{"name": "lab1", "topology": {"nodes": [], "links": []}}')
            open(d + "/home/a/GNS3/images/QEMU/v.qcow2", "wb").write(b"QFI\xfb" + b"\0" * 600)
            plan = common.scan(common.Source(d), platform="gns3")
        self.assertEqual(len([i for i in plan.labs if i.name.endswith("lab1") or "lab1" in i.path]), 1)
        self.assertEqual(len([i for i in plan.images if i.path.endswith("v.qcow2")]), 1)
        text = open(gns3.__file__).read()
        self.assertEqual(text.count("os.path.normpath(Source.join("), 2)

    def test_names_and_forms_of_other_tools_labs(self):
        """agy E-32, E-34."""
        from movein import labtexts
        self.assertTrue(labtexts.is_kathara('LAB_NAME=demo\nr1[0]="A/24" # uplink\nr2[0]="A/24"\n'))
        self.assertFalse(labtexts.is_kathara("nodes:\n  a: |\n    IPS[0]=1\n"))
        spec = [{"key": "s", "name": "link-1", "net": "bridge"}] + [{"key": k, "name": k, "tpl": "vpcs"} for k in "abc"]
        got = labtexts.assemble("x", spec, [[("a", ""), ("b", "")], [("c", ""), ("s", "")]], lambda *a: None, lambda *a: [], lambda *a: {0: "eth0"}, [])
        self.assertEqual(sorted(n["name"] for n in got["networks"]), ["link-1", "link-1-2"])
        y = {"lab": {}, "nodes": [{"id": i, "label": f"p{i}", "node_definition": "desktop"} for i in (0, 1)], "links": [{"id": "l0", "n1": 0, "n2": 1}]}
        self.assertEqual(len(labtexts.read_cml(y, lambda *a: None, lambda *a: [], lambda *a: {0: "eth0"})["nodes"]), 2)

    def test_a_quality_profile_keeps_every_value(self):
        """agy F-11."""
        from test_impairments import impairments
        with tempfile.TemporaryDirectory() as d, patch.object(impairments, "FILE", d + "/i.json"):
            c = types.SimpleNamespace(user={"role": "editor"}, body={"name": "Odd", "delay_ms": 5, "duplicate_pct": 1, "reorder_pct": 2, "corrupt_pct": 3})
            impairments.save(c)
            p = impairments.find("Odd")
        self.assertEqual([p[k] for k in ("duplicate_pct", "reorder_pct", "corrupt_pct")], [1, 2, 3])


if __name__ == "__main__":
    unittest.main()

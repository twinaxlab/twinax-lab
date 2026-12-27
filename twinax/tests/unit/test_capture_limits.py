"""Engine step 6: a capture of a link end ends by itself at its packet limit and/or its time limit, its filter is checked
first, and it is listed with its link (spec section 10, F19)."""
import importlib.util, os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))


def load_core():
    """The real core, under a name of its own (other tests put a stand-in at sys.modules["core"]); no folder is made."""
    spec = importlib.util.spec_from_file_location("core_capture_test", os.path.join(HERE, "..", "..", "core.py"))
    mod = importlib.util.module_from_spec(spec)
    with patch("os.makedirs"):
        spec.loader.exec_module(mod)
    return mod


class Proc:
    def __init__(self, argv, **kw):
        self.argv = argv

    def poll(self):
        return None


class Limits(unittest.TestCase):
    """The limits every capture is asked with (core.capture_limits; the agent that runs the capture applies them)."""
    def setUp(self):
        self.core = load_core()

    def test_a_packet_limit_and_a_time_limit_are_kept_and_no_limit_is_300_s(self):
        self.assertEqual(self.core.capture_limits({"packets": 100, "seconds": 10, "filter": "icmp"}), (10, 100, "icmp"))
        self.assertEqual(self.core.capture_limits({}), (300, 0, ""))

    def test_a_bad_limit_or_filter_is_one_sentence(self):
        with self.assertRaises(self.core.Fail):
            self.core.capture_limits({"packets": -1})
        for bad in ("-w /x", "icmp -z /bin/sh", "-G 1"):                         # review 1, item 4: option injection, as root
            with self.assertRaises(self.core.Fail) as e:
                self.core.capture_limits({"filter": bad})
            self.assertIn("not allowed", e.exception.msg)


class RuntimeLinks(unittest.TestCase):
    def test_each_port_of_a_link_says_its_state_and_end_for_the_canvas(self):
        core = load_core()
        sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
        import engineobj, links
        view = {"id": "lab-1", "nodes": {1: {"interfaces": {0: {"network_id": 1}}}, 2: {"interfaces": {0: {"network_id": 1}}}},
                "networks": {1: {"id": 1, "visibility": 0}}}
        st = links.Store(tempfile.mkdtemp())
        st.set("lab-1", "l1-0", engineobj.link_table(view)["l1-0"], lambda r: {**r, "stopped": True, "disconnected": {"a": False, "b": True}})
        with patch.object(links, "store", lambda: st):
            got = core.link_runtime(view, "lab-1", {})
        self.assertEqual(got[(1, 0)], {"id": "l1-0", "state": "disconnected", "stopped": True, "disconnected": {"a": False, "b": True}, "end": "a",
                                       "conditioning": {"a": None, "b": None}})
        self.assertEqual(got[(2, 0)]["end"], "b")
        with patch.object(links, "store", lambda: links.Store(tempfile.mkdtemp())):
            self.assertEqual(core.link_runtime(view, "lab-1")[(1, 0)]["state"], "up")        # no record: up, with its id


if __name__ == "__main__":
    unittest.main()


class Owners(unittest.TestCase):
    """Audit CB-28: any signed-in user listed, downloaded, stopped and deleted any capture (a capture of a sign-in holds
    the password); after a restart the files stayed on disk, unlisted and never swept."""
    def setUp(self):
        self.core = load_core()
        self.core.CAPDIR = tempfile.mkdtemp()
        self.core.captures.clear()

    def make(self, cid, user):
        path = f"{self.core.CAPDIR}/{cid}.pcap"
        open(path, "wb").write(b"\xd4\xc3\xb2\xa1")
        with self.core.lock:
            self.core.captures[cid] = {"proc": Proc([]), "iface": "nt1", "file": path, "started": 1.0, "seconds": 60,
                                       "user": user, "label": cid, "filter": ""}
            self.core._cap_keep(cid)

    def test_a_capture_is_its_owners_and_the_admins_only_and_comes_back_after_a_restart(self):
        self.make("1-2-0", "alice")
        self.make("1-3-0", "bob")
        alice, admin = {"username": "alice", "role": "user"}, {"username": "root", "role": "admin"}
        self.assertEqual([c["id"] for c in self.core.capture_list(alice)], ["1-2-0"])
        self.assertEqual(sorted(c["id"] for c in self.core.capture_list(admin)), ["1-2-0", "1-3-0"])
        with self.assertRaises(self.core.Fail) as e:
            self.core._cap_mine(alice, "1-3-0")
        self.assertEqual((e.exception.code, e.exception.msg), (404, "no such capture"))   # never "not yours"
        self.assertEqual(oct(os.stat(f"{self.core.CAPDIR}/1-2-0.json").st_mode & 0o777), "0o600")
        self.core.captures.clear()                                    # this service restarted
        self.assertEqual([c["id"] for c in self.core.capture_list(alice)], ["1-2-0"])    # found again, still hers
        self.assertFalse(self.core.capture_list(alice)[0]["running"])
        self.core.capture_stop("1-2-0", delete=True)
        self.assertEqual(sorted(os.listdir(self.core.CAPDIR)), ["1-3-0.json", "1-3-0.pcap"])

    def test_the_packet_view_is_the_owners_too(self):
        """Review 6 round 2, item 5: /capture/packets and /capture/packet had no owner check: another user read the layers
        and hex of someone's capture by its id (<epoch>-<node>-<iface>)."""
        self.make("1-2-0", "alice")
        with patch.dict(sys.modules, {"core": self.core}):
            spec = importlib.util.spec_from_file_location("pcapview_owner_test", os.path.join(HERE, "..", "..", "pcapview.py"))
            pv = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(pv)
        bob = types.SimpleNamespace(user={"username": "bob", "role": "user"}, q={"id": "1-2-0", "n": "1"})
        for route in (pv.r_packet, pv.r_packets):
            with self.assertRaises(self.core.Fail) as e:
                route(bob)
            self.assertEqual(e.exception.code, 404)

    def test_the_list_says_when_the_disk_runs_low(self):
        """Audit CB-28: captures are kept until deleted by hand, so the list warns when the disk runs low (2 GiB or 10 %)."""
        import collections
        self.make("1-2-0", "alice")
        self.make("1-3-0", "bob")
        alice = {"username": "alice", "role": "user"}
        du = collections.namedtuple("du", "total used free")
        with patch("shutil.disk_usage", lambda p: du(100 * 1024 ** 3, 0, 50 * 1024 ** 3)):
            d = self.core.capture_disk(alice)
        self.assertEqual((d["used"], d["warn"]), (4, False))                  # her own capture's bytes only
        with patch("shutil.disk_usage", lambda p: du(100 * 1024 ** 3, 0, 1024 ** 3)):
            self.assertTrue(self.core.capture_disk(alice)["warn"])

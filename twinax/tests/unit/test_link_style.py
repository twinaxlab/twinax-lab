"""F10: a cable's style holds colour, width, line, path shape, bend and label, checked on the server; old styles still read."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import linkstyle


class LinkStyle(unittest.TestCase):
    def test_full_style_kept(self):
        got = linkstyle.clean({"color": "#e11d48", "width": 4, "dash": "dashdot", "shape": "curved", "bend": -40, "label": "uplink"})
        self.assertEqual(got, {"color": "#e11d48", "width": 4, "dash": "dashdot", "shape": "curved", "bend": -40, "label": "uplink"})

    def test_old_three_field_style_still_valid(self):
        self.assertEqual(linkstyle.clean({"color": "#475569", "width": 2, "dash": "dotted"}),
                         {"color": "#475569", "width": 2, "dash": "dotted", "shape": "", "bend": 0, "label": ""})

    def test_empty_means_back_to_default(self):
        self.assertEqual(linkstyle.clean({"color": "", "width": 0, "dash": "", "label": "  "}), {})

    def test_bend_only_for_curves(self):
        self.assertEqual(linkstyle.clean({"shape": "orthogonal", "bend": 50})["bend"], 0)

    def test_refused_with_a_sentence(self):
        for body in ({"color": "red"}, {"width": 9}, {"dash": "wavy"}, {"shape": "spline"}, {"bend": 999}, {"label": "x" * 65},
                     {"width": "wide"}):
            with self.assertRaises(linkstyle.StyleError, msg=body):
                linkstyle.clean(body)

    def test_label_control_characters_removed(self):
        self.assertEqual(linkstyle.clean({"label": "a\nb\tc"})["label"], "a b c")


class LinkStyleOp(unittest.TestCase):
    """Review 2026-12-02: a style is a lab operation (versioned, pushed, with the style it replaced) keyed by the cable's
    own identity; two parallel cables are styled apart; old pair keys move to every cable they drew, none dropped."""
    LAB = """<?xml version="1.0"?><lab name="x" id="y"><topology><nodes>
<node id="1" name="A" type="qemu" ethernet="4" left="0" top="0"><interface id="0" name="g0" type="ethernet" network_id="5"/><interface id="1" name="g1" type="ethernet" network_id="6"/>
<interface id="2" name="g2" type="ethernet" network_id="7"/></node>
<node id="2" name="B" type="qemu" ethernet="4" left="0" top="0"><interface id="0" name="g0" type="ethernet" network_id="5"/><interface id="1" name="g1" type="ethernet" network_id="6"/></node>
</nodes><networks><network id="5" type="bridge" name="c1" left="0" top="0" visibility="0"/><network id="6" type="bridge" name="c2" left="0" top="0" visibility="0"/>
<network id="7" type="bridge" name="LAN" left="0" top="0" visibility="1"/></networks></topology></lab>"""

    def setUp(self):
        import tempfile, types
        from unittest.mock import patch
        self.tmp = tempfile.mkdtemp()
        fake = types.ModuleType("core")
        fake.Fail = type("Fail", (Exception,), {"__init__": lambda self, code, msg: (Exception.__init__(self, msg), setattr(self, "code", code))[0]})
        fake.DATA, fake.EXTRA_ROUTES, fake.TICKS = self.tmp, {}, []
        for n in ("eve", "need_lab", "lab_uuid", "lab_nodes", "lab_paths"):
            setattr(fake, n, lambda *a, **k: None)
        self.core = patch.dict(sys.modules, {"core": fake})
        self.core.start()
        sys.modules.pop("auto", None)
        with patch("threading.Thread.start"):
            import auto                                  # the real data-file lock and reader every writer shares
        self.auto = auto
        self.Fail = fake.Fail
        import unl
        self.events = []
        test = self

        class Lab:
            import threading
            lock = threading.RLock()
            tree = unl.load(self.LAB)
            def emit(self, payload, by, prev=None):
                ev = {"op": payload, "by": by, "prev": prev}
                test.events.append(ev)
                return ev
        self.lab = Lab()
        self.path = os.path.join(self.tmp, "lab.json")
        self.op = lambda op: linkstyle.op_link_style(self.lab, op, {"username": "u"}, None, path_of=lambda *a: self.path)

    def tearDown(self):
        self.core.stop()

    def test_parallel_cables_are_styled_apart(self):
        self.op({"key": "network5", "style": {"color": "#e11d48"}})
        ev = self.op({"key": "network6", "style": {"label": "backup"}})
        styles = ev["op"]["styles"]
        self.assertEqual(styles["network5"]["color"], "#e11d48")
        self.assertEqual(styles["network6"]["color"], "")
        self.assertEqual(styles["network6"]["label"], "backup")

    def test_event_carries_the_style_it_replaced(self):
        self.op({"key": "network5", "style": {"width": 3}})
        ev = self.op({"key": "network5", "style": {"width": 5}})
        self.assertEqual(ev["prev"]["style"]["width"], 3)
        self.assertEqual(ev["op"]["style"]["width"], 5)
        self.assertEqual(self.op({"key": "network5", "style": {}})["op"]["styles"], {})

    def test_old_pair_keys_move_to_every_cable_they_drew_and_nothing_is_dropped(self):
        import json
        with open(self.path, "w") as f:
            json.dump({"link_styles": {"node1|node2": {"color": "#111111", "width": 2, "dash": ""},
                                       "network7|node1": {"color": "#222222", "width": 0, "dash": ""},
                                       "node8|node9": {"color": "#333333", "width": 0, "dash": ""}}}, f)
        styles = self.op({"key": "network5", "style": {"color": "#e11d48"}})["op"]["styles"]
        self.assertEqual(styles["network5"]["color"], "#e11d48")              # the edited cable
        self.assertEqual(styles["network6"]["color"], "#111111")              # its parallel cable kept the old style
        self.assertEqual(styles["node1:2|network7"]["color"], "#222222")      # a port on a visible network
        self.assertEqual(styles["node8|node9"]["color"], "#333333")           # matches no cable: kept as it is
        self.assertNotIn("node1|node2", styles)

    def test_refused_keys_and_styles(self):
        for op in ({"key": "node1|node2", "style": {}}, {"key": "network5", "style": {"color": "red"}}):
            with self.assertRaises(self.Fail):
                self.op(op)
        self.assertEqual(self.events, [])

    def test_one_lock_with_the_other_writers_of_the_data_file(self):
        """Fable round 2: the style op wrote the lab's data file under its own lock while auto.py's writers (groups,
        schedules, git settings) use auto.lock, so one could save a stale copy over the other. Now one lock: a style op
        that starts while another writer holds the file waits for it, and both changes are kept."""
        import json, threading, time
        with open(self.path, "w") as f:
            json.dump({"groups": {"old": [1]}}, f)
        self.auto.lock.acquire()                         # an auto.py writer: read ...
        try:
            d = self.auto.load(self.path)
            t = threading.Thread(target=self.op, args=({"key": "network5", "style": {"color": "#e11d48"}},))
            t.start()
            time.sleep(0.3)
            d["groups"]["new"] = [2]                     # ... change, save
            self.auto.save(self.path, d)
        finally:
            self.auto.lock.release()
        t.join(5)
        with open(self.path) as f:
            got = json.load(f)
        self.assertEqual(got["groups"], {"old": [1], "new": [2]})
        self.assertEqual(got["link_styles"]["network5"]["color"], "#e11d48")

    def test_written_under_a_name_of_its_own(self):
        """Never the temp name auto.save uses (path + ".tmp"), never a half-written file left behind."""
        os.makedirs(self.path + ".tmp")                  # that name taken: the write must not need it
        self.op({"key": "network5", "style": {"width": 2}})
        import json
        with open(self.path) as f:
            self.assertEqual(json.load(f)["link_styles"]["network5"]["width"], 2)
        self.assertEqual([x for x in os.listdir(self.tmp) if x.startswith(".linkstyle-")], [])

    def test_registered_as_a_lab_op(self):
        class L: RUNTIME = {}
        linkstyle.register(L)
        self.assertIs(L.RUNTIME["link_style"], linkstyle.op_link_style)


if __name__ == "__main__":
    unittest.main()


class CurvedLinks(unittest.TestCase):
    """Curved cables (owner 12-02, docs/briefs/curved-links-PLAN.md section 6): "straight" is a shape of its own; a bend is
    kept for an automatic ("") cable too; the key "lab" holds only the lab's default shape."""
    def test_straight_and_automatic_bend(self):
        import linkstyle
        self.assertEqual(linkstyle.clean({"shape": "straight"})["shape"], "straight")
        self.assertEqual(linkstyle.clean({"bend": 40})["bend"], 40)                     # automatic shape keeps a dragged bend
        self.assertEqual(linkstyle.clean({"shape": "orthogonal", "bend": 40})["bend"], 0)

    def test_the_lab_key(self):
        import linkstyle
        self.assertTrue(linkstyle.KEY.fullmatch("lab"))
        self.assertFalse(linkstyle.KEY.fullmatch("labx"))

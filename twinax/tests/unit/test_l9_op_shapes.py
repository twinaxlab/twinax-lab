"""L9 item 3: POST /api/twinax/lab/op (and the lab page's socket, same do_op) answers a malformed op with a 400 that names the
field, never a 500. Part 1 of the EVE removal found a `link` whose ends were not objects answering 500 (AttributeError in
live.check_ports). Every op of the route gets malformed bodies; a new op added to the route without a well-formed example
here fails `test_every_op_of_the_route_has_an_example`, so it is fuzzed too."""
import inspect, io, os, re, shutil, subprocess, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "..")
sys.path.insert(0, SRC)
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


fake_core.Fail = Fail
fake_core.need_lab = lambda user: "/x.yaml"
fake_core.eve = lambda *a, **k: {"data": {"ethernet": {str(i): {"name": f"e{i}"} for i in range(64)}}}
fake_term = types.ModuleType("term")
fake_term.ws_handshake = fake_term.ws_send = fake_term.ws_recv = lambda *args: None
import xml.etree.ElementTree  # noqa: F401  imported before the swap below, so leaving it does not drop the copy live holds
with patch.dict(sys.modules, {"core": fake_core, "term": fake_term}):
    import live
    import unl
engine = live.engine

LAB = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="t" id="00000000-0000-0000-0000-000000000009"><topology><nodes>
<node id="1" name="R1" type="qemu" template="vios" image="vios-1" ethernet="4" cpu="1" ram="512" console="telnet" icon="Router.png" left="1" top="1">
  <interface id="0" name="Gi0/0" type="ethernet" network_id="1"/></node>
<node id="4" name="R4" type="iol" template="iol" image="i1" ethernet="1" serial="1" icon="Router.png" left="1" top="1">
  <interface id="16" name="s1/0" type="serial" remote_id="5" remote_if="16"/></node>
<node id="5" name="R5" type="iol" template="iol" image="i1" ethernet="1" serial="1" icon="Router.png" left="1" top="1">
  <interface id="16" name="s1/0" type="serial" remote_id="4" remote_if="16"/></node>
<node id="6" name="R6" type="qemu" template="vios" image="vios-1" ethernet="4" icon="Router.png" left="1" top="1"/>
</nodes><networks><network id="1" type="bridge" name="n" left="0" top="0" visibility="1"/></networks></topology>
<objects><textobjects><textobject id="1" name="t1" type="text"><data>x</data></textobject></textobjects></objects></lab>"""

# a well-formed body of every op of the route (the lab above): each must pass, and each is the base its malformed twins
# are made from
VALID = {
    "move": {"op": "move", "node": 1.0, "left": 10.25, "top": 20.75},          # the app drags in fractions of a pixel
    "move_many": {"op": "move_many", "items": [{"kind": "node", "id": 1, "left": 5, "top": 6}, {"kind": "network", "id": 1, "left": 7, "top": 8}]},
    "set_node": {"op": "set_node", "id": 1, "attrs": {"name": "R9", "left": 5, "locked": "1", "z": 2}},
    "add_node": {"op": "add_node", "template": "vios", "name": "R", "left": 10, "top": 10, "count": 2},
    "duplicate": {"op": "duplicate", "node": 1},
    "delete_node": {"op": "delete_node", "id": 6},
    "add_network": {"op": "add_network", "id": 9, "type": "bridge", "name": "LAN", "left": 1, "top": 2, "visibility": 1, "icon": "lan.png"},
    "delete_network": {"op": "delete_network", "id": 1},
    "attach": {"op": "attach", "node": 6, "iface": 1, "iface_name": "Gi0/1", "network": 1},
    "detach": {"op": "detach", "node": 1, "iface": 0},
    "link": {"op": "link", "a": {"node": 1, "iface": 1, "iface_name": "Gi0/1"}, "b": {"node": 6, "iface": 2, "type": "ethernet"}},
    "serial_unlink": {"op": "serial_unlink", "node": 4, "iface": 16},
    "serial_link": {"op": "serial_link", "a": {"node": 1, "iface": 32, "type": "serial"}, "b": {"node": 6, "iface": 32}},
    "unlink": {"op": "unlink", "network": 1},
    "add_text": {"op": "add_text", "name": "note", "type": "text", "data": "aGk="},
    "set_text": {"op": "set_text", "id": 1, "name": "t2", "data": "eA=="},
    "delete_text": {"op": "delete_text", "id": 1},
    "set_config": {"op": "set_config", "node": 1, "config": "hostname R1", "boot_from_saved": True},
    "start": {"op": "start", "nodes": [1, 6], "first": True},
    "stop": {"op": "stop", "all": True},
    "wipe": {"op": "wipe", "node": 1},
    "reload": {"op": "reload", "node": "1"},
    "future_op": {"op": "future_op", "id": 1},            # an op added later: the field rules hold for it too
}

WHOLE = ["x", "1.5", 1.5, -0.5, [1], {"n": 1}, True, float("inf"), float("nan")]   # 1.5 was read as 1 (DEC-A item 5)
BAD = {                                                   # a field -> values it must never take
    **{k: WHOLE for k in ("id", "node", "network", "iface", "visibility", "count")},
    "left": ["x", "1.5", [], {}, True, float("inf"), float("nan")], "top": ["y", [1], False, float("-inf")],
    "a": ["x", 5, [1, 2], True], "b": ["x", 5.5, ["node"], False], "attrs": ["x", 5, [["name", "R"]]],
    "nodes": ["12", 5, {"1": 1}, ["x"], [[1]], [True], [None]], "items": ["abc", 5, {"kind": "node"}, ["x"], [5], [None]],
    **{k: [[1], {"x": 1}, True] for k in ("name", "template", "image", "icon", "iface_name", "type", "kind", "data")},
    **{k: ["yes", 2, [1], {}] for k in ("all", "here", "first")},
}
TWINAXED = [("a", "node", "x"), ("a", "iface", [1]), ("b", "type", ["serial"]), ("b", "iface_name", {"x": 1}), ("a", "node", float("inf"))]
ITEMS = [("id", "x"), ("left", "y"), ("kind", [1]), ("top", {}), ("id", float("nan"))]


def route_ops():
    """Every op name the route takes: the runtime verbs and every kind unl.apply knows (read from its source, so a kind
    added there is counted here without anyone remembering to)."""
    kinds = set(re.findall(r'kind == "([a-z_]+)"', inspect.getsource(unl.apply)))
    for group in re.findall(r"kind in \(([^)]*)\)", inspect.getsource(unl.apply)):
        kinds |= set(re.findall(r'"([a-z_]+)"', group))
    return kinds | set(live.RUNTIME)


class Shapes(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.reached = []
        runtime = {k: (lambda k: lambda lab, op, user, cookie, **kw: self.reached.append((k, op)) or {"v": 0})(k) for k in live.RUNTIME}
        for p in (patch.dict(live.RUNTIME, runtime), patch.object(live, "_cluster", lambda: None),
                  patch.object(live, "refresh_cluster", lambda *a, **k: None)):
            p.start(); self.addCleanup(p.stop)
        self.user = {"username": "admin", "role": "admin", "tenant": 0, "lab": "/x.yaml"}
        self.n = 0

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def lab(self):
        self.n += 1
        path = os.path.join(self.dir, f"t{self.n}.unl")
        with open(path, "w") as f:
            f.write(LAB)
        return path

    def code(self, op, path=None):
        """None when the op went through; the Fail's code when refused. Anything else raised is the 500 this is about."""
        try:
            live.do_op(path or self.lab(), op, self.user, "")
            return None
        except Fail as e:
            return e.code

    def test_every_op_of_the_route_has_an_example(self):
        self.assertEqual(route_ops() - set(VALID), set(), "an op of the route without a well-formed example here: add one")

    def test_well_formed_ops_go_through(self):
        ops = route_ops()
        for kind, op in VALID.items():
            if kind not in ops:                          # future_op, or an op another lane has not brought in yet
                continue
            with self.subTest(op=kind):
                self.reached.clear()
                self.assertIsNone(self.code(dict(op)), op)
                if kind in live.RUNTIME:
                    self.assertEqual([k for k, _ in self.reached], [kind])

    def test_malformed_fields_are_a_400_in_every_op(self):
        path, wrong = self.lab(), []
        for kind, base in VALID.items():
            cases = [(f"{k}={v!r}", {**base, k: v}) for k, vals in BAD.items() for v in vals]
            cases += [(f"{e}.{k}={v!r}", {**base, e: {**(base.get(e) if isinstance(base.get(e), dict) else {}), k: v}}) for e, k, v in TWINAXED]
            cases += [(f"items[0].{k}={v!r}", {**base, "items": [{"kind": "node", "id": 1, "left": 1, "top": 1, k: v}]}) for k, v in ITEMS]
            cases += [("count=10**9", {**base, "count": 10 ** 9})] if kind == "add_node" else []
            cases += [("attrs.name={...}", {**base, "attrs": {"name": {"x": 1}}}), ("attrs.icon=[...]", {**base, "attrs": {"icon": [1]}})] \
                if kind == "set_node" else []
            for what, op in cases:
                try:
                    got = self.code(op, path)
                except Exception as e:                   # what the route turned into a 500
                    got = f"{type(e).__name__}: {e}"
                if got != 400:
                    wrong.append(f"{kind} {what}: {got}")
        self.assertEqual(self.reached, [], "a malformed op reached a runtime verb")
        self.assertEqual(wrong, [], f"{len(wrong)} malformed ops not answered 400, first: {wrong[:15]}")

    def test_the_part1_case_names_the_field(self):
        """The case Part 1 found: a link whose ends are not objects."""
        with self.assertRaises(Fail) as e:
            live.do_op(self.lab(), {"op": "link", "a": "R1", "b": 6}, self.user, "")
        self.assertEqual((e.exception.code, e.exception.msg), (400, "link: a must be an object"))

    def test_the_body_and_the_op_name_themselves(self):
        for op in (None, "link", ["link"], 5, {}, {"op": ""}, {"op": ["link"]}, {"op": {"x": 1}}, {"op": 5}, {"op": True}):
            with self.subTest(op=op):
                self.assertEqual(self.code(op), 400)
        for body in ([{"op": "link"}], "link", 5, None):
            with self.subTest(body=body):
                c = types.SimpleNamespace(user=self.user, body=body, cookie="")
                with patch.object(live, "lab_file", lambda user: self.lab()), self.assertRaises(Fail) as e:
                    live.r_op(c)
                self.assertEqual(e.exception.code, 400)

    def test_a_role_user_is_refused_before_the_shape(self):
        """What a role may do is said first (403), whatever the op holds."""
        with self.assertRaises(Fail) as e:
            live.do_op(self.lab(), {"op": "link", "a": "x"}, {**self.user, "role": "user"}, "")
        self.assertEqual(e.exception.code, 403)


class NotJson(unittest.TestCase):
    """A body that is not JSON (or is nested too deep for the parser) is the caller's mistake: 400 on every POST route, op included."""
    def test_400(self):
        prog = r"""
import io, json, sys
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
with patch("os.makedirs"):
    import core
got = []
for body in (b"{not json", b"[" * 100000, b"\xff\xfe"):
    h = object.__new__(core.H)
    h.path = "/lab/op"; h.client_address = ("10.0.0.9", 1)
    h.headers = {"Content-Length": str(len(body)), "X-Requested-With": "twinax", "Cookie": ""}
    h.rfile = io.BytesIO(body)
    h.connection = type("Conn", (), {"gettimeout": lambda s: None, "settimeout": lambda s, t: None})()   # read_body keeps a read limit (L4)
    h.reply = lambda code, obj=None, **k: got.append([code, (obj or {}).get("message")])
    with patch.object(core, "whoami", side_effect=core.Fail(401, "not signed in")):
        h.handle_one("POST")
print(json.dumps(got))
"""
        r = subprocess.run([sys.executable, "-c", prog, os.path.abspath(SRC)], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(__import__("json").loads(r.stdout.strip().splitlines()[-1]), [[400, "the request body is not valid JSON"]] * 3)


if __name__ == "__main__":
    unittest.main()

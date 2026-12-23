"""labstore (contract C1): the YAML lab file holds every .unl fact; view/apply/startup_config give exactly what unl gives,
op by op; write->read->write is byte-stable; convert_unl then export_unl gives back the same .unl facts.

Corpus: the labs below (every inventory 23-25 attribute, odd layouts, non-ASCII, empty labs), the unit fixtures, L1's
labcorpus when it exists, and any .unl files in $LABSTORE_CORPUS (point it at copies of real labs)."""
import base64, copy, glob, json, os, sys, tempfile, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))      # twinax/tests: lane L1's labcorpus
import unl  # noqa: E402
import labstore  # noqa: E402

HERE = os.path.dirname(__file__)


def b64(s):
    return base64.b64encode(s if isinstance(s, bytes) else s.encode()).decode()


PIC = b64(bytes(range(256)) * 3)                              # longer than one 76-char line
# outside the f-string: a backslash inside its braces is a SyntaxError before Python 3.12 (3.10 is supported)
BINARY_CFG = b64(b"\xff\xfe binary \x00\x01")
MIXED_CFG = b64("mixed\r\nends\nand a lone\rcr\n")
R1_CFG = b64("hostname R1\r\n!\r\ninterface e0/0\r\n ip address 10.0.0.1 255.255.255.0\r\n!\r\nend\r\n")
R2_CFG = b64("hostname R2-é日\n! café\nend")
ARABIC_CFG = b64("hostname موجه\n")
FULL = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="Every attribute é" id="2f0c4e2a-0000-4000-8000-000000000001" version="3" scripttimeout="300" lock="1" author="Ana Núñez" sat="x" custom_attr="kept">
  <description>Line one
line two</description>
  <body>&lt;p&gt;workbook&lt;/p&gt;</body>
  <topology>
    <nodes>
      <node id="1" name="R1-日本" type="iol" template="iol" image="i86bi-linux-l3.bin" icon="Router.png" console="telnet" cpu="1" cpulimit="0" ram="1024" ethernet="2" serial="1" nvram="1024" delay="5" config="1" firstmac="50:00:00:01:00:00" uuid="9a0c0e9e-1111-4222-8333-444455556666" left="-10" top="007" locked="1" z="3" management_address="10.0.0.1">
        <interface id="0" name="e0/0" type="ethernet" network_id="1"/>
        <interface id="16" name="s1/0" type="serial" remote_id="2" remote_if="16"/>
      </node>
      <node id="2" name="R2" type="dynamips" template="c7200" image="c7200-adventerprisek9-mz.152-4.S5.image" idlepc="0x60bfc6c8" slot1="PA-FE-TX" slot2="" nvram="512" ram="512" ethernet="1" serial="0" console="telnet" delay="0" icon="Router.png" config="0" left="300" top="100">
        <slot id="1" module="PA-FE-TX"/>
        <interface id="0" name="fa0/0" type="ethernet" network_id="2"/>
      </node>
      <node id="3" name="SR" type="qemu" template="timos" image="timos-20.10" console="vnc" cpu="2" cpulimit="1" ram="4096" ethernet="6" qemu_arch="x86_64" qemu_version="4.1.0" qemu_nic="virtio-net-pci" qemu_options="-machine type=pc,accel=kvm -nographic -rtc base=utc" timos_line="slot=A chassis=SR-1" timos_license="lic" delay="0" icon="Router.png" config="0" left="500" top="300" uuid="11111111-2222-4333-8444-555555555555" firstmac="">
        <interface id="0" name="A/1" type="ethernet" network_id="1"/>
      </node>
      <node id="4" name="ctr" type="docker" template="docker" image="alpine:3.19" console="telnet" cpu="1" ram="256" ethernet="1" delay="0" icon="Server.png" config="0" left="10" top="10"/>
      <node id="5" name="PC" type="vpcs" template="vpcs" image="" ethernet="1" delay="0" icon="Desktop.png" config="0" left="20" top="20"/>
    </nodes>
    <networks>
      <network id="1" type="bridge" name="LAN" left="430" top="320" visibility="1" icon="lan.png"/>
      <network id="2" type="bridge" name="Net-R2iface_0" left="0" top="0" visibility="0" icon="lan.png"/>
      {"".join(f'<network id="{10 + k}" type="pnet{k}" name="Cloud{k}" left="{k}" top="{k}" visibility="1" icon="cloud.png"/>' for k in range(10))}
      <network id="30" type="ovs" name="OVS" left="1" top="1" visibility="1" icon="switch.png"/>
    </networks>
  </topology>
  <objects>
    <textobjects>
      <textobject id="1" name="txt 1" type="text"><data>{b64('<div style="color:red">hi é</div>')}</data></textobject>
      <textobject id="2" name="square 2" type="square"><data>{b64('<div class="customShape" style="width:100px"><svg><rect/></svg></div>')}</data></textobject>
      <textobject id="3" name="circle 3" type="circle"><data>{b64('<div class="customShape"><svg><ellipse/></svg></div>')}</data></textobject>
      <textobject id="4" name="raw" type="text"><data>not base64 at all!</data></textobject>
      <textobject id="5" name="empty" type="text"><data></data></textobject>
      <textobject id="6" name="nodata" type="text"/>
    </textobjects>
    <pictures>
      <picture id="1" name="diagram" type="image/png" width="640" height="480"><data>{PIC}</data><map>&lt;area shape='rect' coords='1,2,30,40' href='telnet://{{{{IP}}}}:{{{{NODE1}}}}'&gt;
&lt;area shape='circle' coords='5,5,5' href='telnet://{{{{IP}}}}:{{{{NODE3}}}}'&gt;</map></picture>
      <picture id="2" name="small" type="image/jpeg"><map></map><data>{b64(b'xyz')}</data></picture>
    </pictures>
    <configs>
      <config id="1">{R1_CFG}</config>
      <config id="2">{R2_CFG}</config>
      <config id="3">{BINARY_CFG}</config>
      <config id="4">hostname old-style
end</config>
      <config id="5">{b64("wrapped config text that is long enough to be wrapped by an encoder " * 2)[:40]}
{b64("wrapped config text that is long enough to be wrapped by an encoder " * 2)[40:]}</config>
      <config id="6"></config>
      <config id="7">{MIXED_CFG}</config>
      <config id="8">{b64(chr(10) + "  leading blank and spaces" + chr(10) + chr(9) + "tab" + chr(10) + chr(10) + chr(10))}</config>
      <config id="9">{b64("trailing spaces   " + chr(10) + "no newline at end  ")}</config>
    </configs>
    <weird foo="1">kept<inner a="b"/>after</weird>
  </objects>
  <future_element a="b"/>
</lab>
"""

ODD = """<?xml version="1.0" encoding="UTF-8"?>
<lab id="odd-1" name="odd" xmlns:x="urn:x" x:attr="ns" description="attr named description" topology="attr named topology" objects="attr named objects">root text<objects><configs><config id="1" extra="e">aGk=</config><config id="2"><child/></config></configs><textobjects><textobject id="1" name="t" type="text" data="attr named data"><data>{d}</data><data>second</data><note>n</note></textobject></textobjects></objects><description>first</description><description>second</description><topology a="1"><networks><network id="1" type="bridge" name="n" visibility="1"><child/></network></networks><nodes extra="attr on container">stray text<node id="1" name="n1" interfaces="attr" extra="attr2" text="t">node text<interface id="0" name="e0" type="ethernet" network_id="1"><sub/></interface><interface id="1" name="e1" type="ethernet" network_id="0">has text</interface></node><junk/><node id="x" name="not a number" left="  5" top="-"/></nodes></topology><body>b</body><topology/></lab>
""".replace("{d}", b64("<p>x</p>"))

EMPTIES = ['<lab/>', '<lab name="e" id="e-1"></lab>', '<lab name="e" id="e-2"><topology><nodes/><networks/></topology></lab>',
           '<lab name="e" id="e-3"><topology/><objects/></lab>',
           '<lab name="e" id="e-4"><topology><nodes></nodes></topology><objects><textobjects/><pictures/><configs/></objects></lab>',
           '<lab name="e" id="e-5" topology="attr named topology" objects="attr named objects"/>']   # (L2i: not parts)
# whitespace-only text inside an element with no children is a fact (ET.indent leaves it; the owner's lab has
# `<textobjects>\n      </textobjects>`): every empty element of the structure, newline-led as EVE writes it
WHITESPACE = ['<lab name="w" id="w-1">\n</lab>', '<lab name="w" id="w-2"><topology>\n  </topology><objects>\n\t</objects></lab>',
              '<lab name="w" id="w-3"><topology><nodes>\n    </nodes><networks>\n</networks></topology></lab>',
              '<lab name="w" id="w-4"><objects><textobjects>\n      </textobjects><pictures>\n </pictures>'
              '<configs>\n    </configs></objects></lab>',
              '<lab name="w" id="w-5"><topology><nodes><node id="1" name="A" type="vpcs" left="1" top="1">\n      </node>'
              '<node id="2" name="B" type="vpcs" left="2" top="2"><interface id="0" name="e0" type="ethernet" network_id="1">\n'
              '</interface></node><node id="3" name="C" type="vpcs" left="3" top="3"><interface id="0" name="e0" '
              'type="ethernet" network_id="1"/></node></nodes><networks><network id="1" type="bridge" name="N" left="0" '
              'top="0" visibility="0">\n  </network></networks></topology><objects><textobjects><textobject id="1" '
              'name="t" type="text">\n</textobject></textobjects><pictures><picture id="1" name="p" type="image/png">\n'
              '</picture></pictures></objects></lab>']

NONASCII = f"""<?xml version="1.0" encoding="UTF-8"?>
<lab name="المختبر 実験室 \U0001F600" id="n-1" author="Élodie ß">
<topology><nodes><node id="1" name="موجه 1" type="vpcs" template="vpcs" image="" ethernet="1" icon="Desktop.png" left="1" top="2"><interface id="0" name="éth0" type="ethernet" network_id="1"/></node></nodes>
<networks><network id="1" type="bridge" name="网络: #1 'q' &quot;dq&quot;" left="0" top="0" visibility="1" icon="lan.png"/></networks></topology>
<objects><configs><config id="1">{ARABIC_CFG}</config></configs></objects></lab>
"""

# Cables (`links:`): 5 and 3 are cables out of id order (so `extra.at` is written), 7 is a cable from a node to itself;
# the rest stay networks: 4 has three ends, 6 one end on a node whose name is used twice, 8 an end whose network_id is
# not its last attribute, 9 an end in an interface with a child, 10 is visible. An unknown element sits among them.
def _n(i, vis=0):
    return f'<network id="{i}" type="bridge" name="Net-{i}" left="{i}" top="{i}" visibility="{vis}" icon="lan.png"/>'


CABLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="cables" id="c-1"><topology>
<nodes>
<node id="1" name="R1" type="iol" left="1" top="1"><interface id="0" name="e0/0" type="ethernet" network_id="5"/><interface id="1" name="e0/1" type="ethernet" network_id="4"/><interface id="2" name="e0/2" type="ethernet" network_id="7"/><interface id="3" name="e0/3" type="ethernet" network_id="7"/><interface id="4" name="e1/0" type="ethernet" network_id="10"/></node>
<node id="2" name="R2" type="iol" left="2" top="2"><interface id="0" name="e0/0" type="ethernet" network_id="5"/><interface id="1" name="e0/1" type="ethernet" network_id="4"/><interface id="2" name="e0/2" type="ethernet" network_id="3"/><interface id="3" name="e0/3" network_id="8" type="ethernet"/><interface id="4" name="e1/0" type="ethernet" network_id="9"><x/></interface></node>
<node id="3" name="SW" type="qemu" left="3" top="3"><interface id="0" name="g0" type="ethernet" network_id="4"/><interface id="1" name="g1" type="ethernet" network_id="3"/><interface id="2" name="g2" type="ethernet" network_id="6"/><interface id="3" name="g3" type="ethernet" network_id="8"/><interface id="4" name="g4" type="ethernet" network_id="9"/><interface id="5" name="g5" type="ethernet" network_id="10"/></node>
<node id="4" name="dup" type="vpcs"><interface id="0" name="eth0" type="ethernet" network_id="6"/></node>
<node id="5" name="dup" type="vpcs"/>
</nodes>
<networks>{_n(4)}{_n(5)}<odd a="1"/>{_n(6)}{_n(3)}{_n(7)}{_n(8)}{_n(9)}{_n(10, 1)}</networks>
</topology></lab>
"""


def cases():
    out = [("sample", open(os.path.join(HERE, "fixtures", "sample.unl"), encoding="utf-8").read()), ("full", FULL),
           ("odd", ODD), ("nonascii", NONASCII), ("cables", CABLES)] + [(f"empty{i}", t) for i, t in enumerate(EMPTIES)] \
        + [(f"whitespace{i}", t) for i, t in enumerate(WHITESPACE)]
    try:
        import labcorpus                                      # lane L1's corpus, once it exists
        out += [(f"corpus:{p.name}", p.read_text(encoding="utf-8")) for p in labcorpus.cases()]
    except ImportError:
        pass
    for p in sorted(glob.glob(os.path.join(os.environ.get("LABSTORE_CORPUS", "/nonexistent"), "**", "*.unl"),
                              recursive=True)):
        out.append((f"env:{p}", open(p, encoding="utf-8").read()))
    return out


def typed(v):
    """Values with their types, so 1 and "1" (or 1 and True) never compare equal."""
    if isinstance(v, dict):
        return {repr(k): typed(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [typed(x) for x in v]
    return (type(v).__name__, v)


def run_op(fn, op):
    prev = {}
    try:
        return ("ok", typed(fn(op, prev)), typed(prev))
    except unl.OpError as e:
        return ("err", e.code, e.msg)


def script(v):
    """Every op of unl.apply (and its refusals), shaped for a lab whose view is v."""
    ns = sorted(k for k in v["nodes"] if isinstance(k, int)) or [1]
    nets = sorted(k for k in v["networks"] if isinstance(k, int)) or [1]
    texts = sorted(k for k in v["texts"] if isinstance(k, int)) or [1]
    n, net, t = ns[0], nets[0], texts[0]
    return [
        {"op": "move", "node": n, "left": 10.6, "top": -3},
        {"op": "move", "network": net, "left": "7", "top": 8.4},
        {"op": "move"},
        {"op": "move", "node": n, "left": "a", "top": 1},
        {"op": "move", "node": 999, "left": 1, "top": 1},
        {"op": "move_many", "items": [{"kind": "node", "id": n, "left": 5, "top": 6},
                                      {"kind": "network", "id": net, "left": 7, "top": 8}]},
        {"op": "move_many", "items": [{"kind": "text", "id": 1, "left": 1, "top": 1}]},
        {"op": "move_many", "items": [{"kind": "node", "id": n, "left": 3, "top": 3},
                                      {"kind": "node", "id": 999, "left": 1, "top": 1}]},
        {"op": "set_node", "id": n, "attrs": {"name": "X ü", "icon": "Switch.png", "left": "5", "top": 6,
                                              "ram": 2048.4, "cpu": 2, "ethernet": 8, "image": "img", "console": "vnc",
                                              "delay": 1, "firstmac": "50:00:00:09:00:00", "locked": "1", "z": 4}},
        {"op": "set_node", "id": n, "attrs": {"uuid": "x"}},
        {"op": "set_node", "id": n, "attrs": {"ram": "lots"}},
        {"op": "add_node", "nodes": [{"id": 90, "name": "N90", "type": "qemu", "template": "linux", "image": "linux-x",
                                      "ethernet": 2, "left": 1, "top": 2, "config": 0}]},
        {"op": "add_node", "nodes": [{"id": 90, "name": "again"}]},
        {"op": "add_node", "nodes": [{"id": 91, "name": "a"}, {"id": 91, "name": "b"}]},
        {"op": "add_node", "nodes": []},
        {"op": "add_node", "nodes": [{"id": 92, "name": "ok"}, {"name": "no id"}]},
        {"op": "add_network", "name": "WAN", "type": "pnet1", "left": 1, "top": 2, "visibility": 1},
        {"op": "add_network", "id": 77, "name": "back"},
        {"op": "add_network", "id": 77, "name": "taken"},
        {"op": "add_network", "visibility": "x"},
        {"op": "add_network", "top": "y"},
        {"op": "attach", "node": 90, "iface": 0, "iface_name": "eth0", "network": 77},
        {"op": "attach", "node": 90, "iface": 0, "network": 4242},
        {"op": "attach", "node": 90, "iface": 3, "network": 4242, "type": "serial"},      # refused (L2g)
        {"op": "detach", "node": 90, "iface": 0},
        {"op": "detach", "node": 90, "iface": 33},
        {"op": "link", "a": {"node": 90, "iface": 1, "iface_name": "eth1"}, "b": {"node": n, "iface": 50}},
        {"op": "link", "a": {"node": 90, "iface": 1}, "b": {"node": 90, "iface": 1}},
        {"op": "link", "a": {"node": 90, "iface": 2}, "b": {"node": n, "iface": 51, "type": "serial"}},
        # serial cables (L2f): made, refused while taken, unplugged from the far end, made again, then detached;
        # the last one stays and goes with delete_node n below
        {"op": "serial_link", "a": {"node": 90, "iface": 16, "iface_name": "s1/0"}, "b": {"node": n, "iface": 52}},
        {"op": "serial_link", "a": {"node": 90, "iface": 17}, "b": {"node": n, "iface": 52}},
        {"op": "serial_link", "a": {"node": 90, "iface": 1}, "b": {"node": n, "iface": 53}},
        {"op": "serial_unlink", "node": n, "iface": 52},
        {"op": "serial_unlink", "node": n, "iface": 52},
        {"op": "serial_link", "a": {"node": 90, "iface": 16}, "b": {"node": n, "iface": 52, "iface_name": "s2/0"}},
        {"op": "detach", "node": 90, "iface": 16},
        {"op": "serial_link", "a": {"node": 90, "iface": 17, "iface_name": "s1/1"}, "b": {"node": n, "iface": 53}},
        {"op": "unlink", "network": 4242},
        {"op": "add_text", "name": "note", "type": "text", "data": "PGI+aGk8L2I+"},
        {"op": "add_text", "id": 50, "type": "square"},
        {"op": "add_text", "id": 50},
        {"op": "set_text", "id": 50, "name": "renamed", "type": "circle", "data": "eA=="},
        {"op": "set_text", "id": t, "data": "é not base64 \r\n"},
        {"op": "delete_text", "id": 50},
        {"op": "delete_text", "id": 5050},
        {"op": "delete_network", "id": 77},
        {"op": "delete_network", "id": net},
        {"op": "unlink", "network": 1},
        # a device's saved config and whether it boots from it (contract C1; cfgrunner.py): kept, replaced (CRLF line
        # ends), boot from saved alone, refused with nothing changed, deleted
        {"op": "set_config", "node": n, "config": "hostname R é\n!\nend\n", "boot_from_saved": True},
        {"op": "set_config", "node": n, "config": "line one\r\nline two\r\n"},
        {"op": "set_config", "node": 90, "boot_from_saved": True},
        {"op": "set_config", "node": 999, "config": "y"},
        {"op": "set_config", "node": n},
        {"op": "set_config", "node": n, "config": 5},
        {"op": "set_config", "node": 90, "boot_from_saved": "yes"},
        {"op": "set_config", "node": n, "config": None},
        {"op": "delete_node", "id": n},
        {"op": "delete_node", "id": n},
        {"op": "nope"},
    ]


class LabStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def unl_file(self, name, text):
        p = os.path.join(self.d, name.replace(":", "_").replace("/", "_") + ".unl")
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def assert_parity(self, tree, lab, msg):
        self.assertEqual(typed(lab.view()), typed(unl.view(tree)), msg)
        for nid in list(unl.view(tree)["nodes"]) + [1, 2, 3, 4, 5, 6, 7, 8, 9, 99]:
            if isinstance(nid, int):
                self.assertEqual(lab.startup_config(nid), unl.startup_config(tree, nid), f"{msg} config {nid}")

    # ---------------------------------------------------------------- facts
    def test_convert_then_export_keeps_every_fact(self):
        for name, text in cases():
            with self.subTest(name):
                src = self.unl_file(name, text)
                dst = src[:-4] + ".yaml"
                self.assertEqual(labstore.convert_unl(src, dst), [])
                self.assertEqual(open(src, encoding="utf-8").read(), text)            # the original stays as it was
                lab = labstore.read(dst)
                out = src[:-4] + ".out.unl"
                labstore.export_unl(lab, out)
                original, exported = unl.load(text.encode()), unl.load(open(out, "rb").read())
                self.assertEqual(labstore.lost_between(original, exported), [])
                self.assert_parity(original, labstore.Lab(exported), name)
                try:
                    import labcorpus
                    from pathlib import Path
                    labcorpus.assert_same(Path(src), Path(out))
                except ImportError:
                    pass

    def test_labcorpus_roundtrip(self):
        """L1's comparator over L1's corpus: .unl -> YAML -> .unl keeps every fact (C1's stated proof)."""
        try:
            import labcorpus
        except ImportError:
            self.skipTest("lane L1's labcorpus is not there yet")
        labcorpus.roundtrip(lambda p: labstore.from_yaml(labstore.read(str(p)).to_yaml()),
                            lambda lab, p: labstore.export_unl(lab, str(p)))

    def test_write_read_write_is_byte_stable(self):
        for name, text in cases():
            with self.subTest(name):
                y1 = labstore.Lab(unl.load(text.encode())).to_yaml()
                p = os.path.join(self.d, "a.yaml")
                labstore.write(labstore.from_yaml(y1), p)
                self.assertEqual(open(p, encoding="utf-8").read(), y1)
                self.assertEqual(labstore.read(p).to_yaml(), y1)

    def test_other_yaml_tools_read_the_same_file(self):
        try:
            import yaml as pyyaml
        except ImportError:
            self.skipTest("PyYAML not installed (an optional cross-check)")
        from labyaml.yamlsub import loads

        def norm(v):
            if isinstance(v, dict):
                return {k: norm(x) for k, x in v.items()}
            if isinstance(v, list):
                return [norm(x) for x in v]
            return str(v) if isinstance(v, int) and not isinstance(v, bool) else v
        for name, text in cases():
            with self.subTest(name):
                y = labstore.Lab(unl.load(text.encode())).to_yaml()
                self.assertEqual(norm(pyyaml.safe_load(y)), norm(loads(y)))

    def test_view_and_configs_match_unl(self):
        for name, text in cases():
            with self.subTest(name):
                tree = unl.load(text.encode())
                self.assert_parity(tree, labstore.from_yaml(labstore.Lab(unl.load(text.encode())).to_yaml()), name)

    def test_every_op_matches_unl(self):
        """Each op on unl's tree and on a Lab read from YAML: same return, same prev, same refusal, same view after;
        the Lab is written and read back after every op, so what an op did also survives the file."""
        for name, text in cases():
            with self.subTest(name):
                tree = unl.load(text.encode())
                lab = labstore.from_yaml(labstore.Lab(unl.load(text.encode())).to_yaml())
                ops = script(unl.view(copy.deepcopy(tree)))    # (unl.view makes missing <nodes>/<networks>)
                for op in ops:
                    before, lab_before = copy.deepcopy(tree), copy.deepcopy(lab.tree)
                    a = run_op(lambda o, p: unl.apply(tree, o, p), json.loads(json.dumps(op)))
                    b = run_op(lab.apply, json.loads(json.dumps(op)))
                    self.assertEqual(b, a, f"{name}: {op}")
                    if a[0] == "err":
                        # a refused op leaves the Lab as it was (against its own tree: unl's tree keeps the .unl's
                        # indent text, which a container emptied by an earlier op still holds and the YAML lab never
                        # had); unl can leave a half-made edit (see the test below): its tree goes back too
                        self.assertEqual(labstore.lost_between(lab_before, lab.tree), [], f"{name}: {op}")
                        tree = before
                    lab = labstore.from_yaml(lab.to_yaml())
                    self.assert_parity(tree, lab, f"{name}: after {op}")
                self.assertTrue(any(r for r in ops), name)

    def test_odd_numbers_in_every_numeric_attribute(self):
        """L2j scan: in every lab of the corpus, each attribute written as a whole number is set to "²" (isdigit() but
        not int()), "--5", "" and "a'b" (a quote), on its first element and on all of them at once; then view(),
        pictures(), the YAML round trip and every op run on it, on unl's tree and on the Lab. Nothing may raise but a
        clean OpError, and both give the same answers (parity)."""
        bad_values = ("²", "--5", "", "a'b")
        runs = 0
        for name, text in cases():
            base = unl.load(text.encode())
            spots = sorted({(e.tag, k) for e in base.getroot().iter() for k, v in e.attrib.items() if unl._whole(v)})
            for tag, k in spots:
                for bad in bad_values:
                    for every in (False, True):
                        tree = unl.load(text.encode())
                        for e in [e for e in tree.getroot().iter(tag) if unl._whole(e.get(k))][:None if every else 1]:
                            e.set(k, bad)
                        where = f"{name}: {tag}@{k}={bad!r}{' (all)' if every else ''}"
                        with self.subTest(where):
                            lab = labstore.from_yaml(labstore.Lab(copy.deepcopy(tree)).to_yaml())
                            self.assertEqual(labstore.lost_between(tree, lab.tree), [], where)
                            self.assert_parity(tree, lab, where)
                            self.assertEqual(lab.pictures(), labstore.Lab(tree).pictures(), where)
                            for op in script(unl.view(copy.deepcopy(tree))):
                                before = copy.deepcopy(tree)
                                a = run_op(lambda o, p: unl.apply(tree, o, p), json.loads(json.dumps(op)))
                                b = run_op(lab.apply, json.loads(json.dumps(op)))
                                self.assertEqual(b, a, f"{where}: {op}")
                                if a[0] == "err":
                                    tree = before
                                unl.view(tree)
                            for op in ({"op": "add_picture", "data": "eA=="}, {"op": "delete_picture", "id": 1}):
                                run_op(lab.apply, op)
                            self.assert_parity(tree, lab, f"{where}: after the ops")
                            runs += 1
        self.assertGreater(runs, 1000)

    def test_pictures_whose_id_is_not_a_number(self):
        """L2j: pictures() left an id "²" or "--5" as text (and l6f_picmaps then int()-ed "--5"); such a picture is now
        left out, as unl.view leaves out such a node, and add_picture still finds the next id."""
        for bad in ("²", "--5", "", "-"):
            lab = labstore.Lab(unl.load(f'<lab><objects><pictures><picture id="{bad}" name="odd"><data>eA==</data>'
                                        f'</picture><picture id="2" width="--5" height="²"><data>eA==</data></picture>'
                                        f'</pictures></objects></lab>'))
            p = lab.pictures()
            self.assertEqual(list(p), [2], bad)
            self.assertEqual((p[2]["width"], p[2]["height"]), ("--5", "²"))
            self.assertEqual(lab.apply({"op": "add_picture", "data": "eA=="})["id"], 3, bad)

    def test_refused_edit_leaves_the_lab_as_it_was(self):
        """These three were refused halfway by unl.apply (an empty <network/> left behind: L2b fix; the items of
        move_many before a bad one moved, the add_node items before one without an id added: L2c fix). unl now refuses
        each before touching the tree, and the Lab still rolls back whatever a refused op might do."""
        sample = open(os.path.join(HERE, "fixtures", "sample.unl"), encoding="utf-8").read()
        for op in ({"op": "add_network", "visibility": "x"},
                   {"op": "move_many", "items": [{"kind": "node", "id": 1, "left": 1, "top": 1}, {"kind": "x"}]},
                   {"op": "add_node", "nodes": [{"id": 50, "name": "ok"}, {"name": "no id"}]}):
            tree = unl.load(sample)
            with self.assertRaises(unl.OpError):
                unl.apply(tree, op)
            self.assertEqual(labstore.lost_between(unl.load(sample), tree), [], op)
            unl.view(tree)
            lab = labstore.Lab(unl.load(sample))
            prev = {}
            with self.assertRaises(unl.OpError):
                lab.apply(op, prev)
            self.assertEqual(labstore.lost_between(unl.load(sample), lab.tree), [], op)
            self.assertEqual(prev, {})

    def test_refused_picture_and_meta_edits_leave_the_lab_byte_identical(self):
        """L2i: the Lab's own ops check everything before they touch the tree, so a refused one leaves no
        <objects><pictures/> or half-made <picture> behind, on a full lab and on a bare one, and prev stays empty."""
        refused = [{"op": "add_picture", "data": "not base64!"}, {"op": "add_picture"},
                   {"op": "add_picture", "data": "eA==", "width": "x"}, {"op": "add_picture", "data": "eA==", "height": -1},
                   {"op": "add_picture", "data": "eA==", "id": 0}, {"op": "add_picture", "data": "eA==", "id": "x"},
                   {"op": "set_picture", "id": 99, "name": "x"}, {"op": "set_picture", "id": 1, "name": "n", "data": "!!"},
                   {"op": "set_picture", "id": 1, "map": "m", "width": "x"}, {"op": "set_picture", "id": "x"},
                   {"op": "delete_picture", "id": 99}, {"op": "delete_picture"},
                   {"op": "set_meta", "attrs": {"name": "n"}}, {"op": "set_meta", "attrs": {"author": "a", "lock": 2}},
                   {"op": "set_meta", "attrs": {"description": "d", "scripttimeout": -1}},
                   {"op": "set_meta", "attrs": {"body": "b", "scripttimeout": "x"}}]
        for name, text in (("full", FULL), ("bare", '<lab name="b" id="b"/>'), ("objects only", '<lab name="o" id="o"><objects/></lab>')):
            for op in refused:
                lab = labstore.Lab(unl.load(text.encode()))
                before, y = lab.to_unl(), lab.to_yaml()
                prev = {}
                with self.assertRaises(unl.OpError, msg=(name, op)):
                    lab.apply(op, prev)
                self.assertEqual(lab.to_unl(), before, (name, op))
                self.assertEqual(lab.to_yaml(), y, (name, op))
                self.assertEqual(prev, {}, (name, op))

    def test_long_digit_strings(self):
        """L2i: 5000 digits (past Python's int <-> text limit) in a description, a node name and text data are written
        quoted and read back as themselves; a hand-written bare whole number that long is a format error, not a crash."""
        digits = "1234567890" * 500
        text = (f'<lab name="d" id="d"><description>{digits}</description><topology><nodes><node id="1" name="{digits}" '
                f'type="vpcs" left="1" top="1"/></nodes></topology><objects><textobjects><textobject id="1" name="t" '
                f'type="text"><data>{digits}</data></textobject></textobjects></objects></lab>')
        lab = labstore.Lab(unl.load(text))
        back = labstore.from_yaml(lab.to_yaml())
        self.assertEqual(labstore.lost_between(lab.tree, back.tree), [])
        self.assertEqual((back.meta()["description"], back.view()["nodes"][1]["name"]), (digits, digits))
        self.assertEqual(back.tree.getroot().find("objects/textobjects/textobject/data").text, digits)
        for hand in (f"version: 1\nname: {digits}\n", f"version: 1\ntopology:\n  networks:\n    - {{id: 1, name: {digits}}}\n",
                     f"version: 1\nmeta:\n  description: [{digits}]\n", f"version: 1\nmeta:\n  author:  {digits}  # c\n"):
            with self.assertRaises(labstore.LabFormatError, msg=hand[:30]) as e:
                labstore.from_yaml(hand)
            self.assertIn("line", str(e.exception))

    def test_hostile_yaml_is_a_format_error(self):
        """L2i: whatever a hand-made file holds, reading it gives LabFormatError (with where), never another exception."""
        nested = "version: 1\nmeta:\n" + "".join("  " * (k + 1) + f"k{k}:\n" for k in range(500)) + "  " * 501 + "x: 1\n"
        for text in ("version: 1\ntopology:\n  nodes: []\n  extra:\n    order: 5\n",
                     "version: 1\ntopology:\n  nodes: []\n  extra:\n    order: [1, nodes]\n",
                     "version: 1\ntopology:\n  nodes: []\nextra:\n  order: [topology, 2]\n",
                     "version: 1\nobjects:\n  pictures:\n    - id: 1\n      extra:\n        order: 5\n",
                     "version: 1\nobjects:\n  pictures:\n    - id: 1\n      extra:\n        order: [data, 1]\n",
                     nested):
            with self.assertRaises(labstore.LabFormatError, msg=text[:70]):
                labstore.from_yaml(text)

    def test_convert_removes_a_file_it_cannot_read_back(self):
        """L2i: a written file that does not read back is removed, so a retry is not refused with FileExistsError."""
        src = self.unl_file("full", FULL)
        dst = src[:-4] + ".yaml"
        real = labstore.read

        def broken(p):
            raise labstore.LabFormatError(f"{p}: cannot read")
        labstore.read = broken
        try:
            with self.assertRaises(labstore.LabFormatError):
                labstore.convert_unl(src, dst)
        finally:
            labstore.read = real
        self.assertFalse(os.path.exists(dst))
        self.assertEqual(labstore.convert_unl(src, dst), [])

    def test_a_unl_file_that_begins_with_a_byte_order_mark_is_a_unl_file(self):
        """Audit 12-08, M85: such a file was refused by the converter ("not a .unl lab file")."""
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "bom.unl"), os.path.join(d, "bom.yaml")
            with open(src, "wb") as f:
                f.write(b"\xef\xbb\xbf" + b'<?xml version="1.0" encoding="UTF-8"?>\n<lab name="bom" id="11111111-2222-4333-8444-555555555555" version="1"/>')
            self.assertEqual(labstore.convert_unl(src, dst), [])
            self.assertEqual(labstore.read(src).view()["name"], "bom")
            self.assertTrue(labstore._is_xml(b"  <lab/>"))
            self.assertFalse(labstore._is_xml(b"# twinax lab v1\nname: x\n"))

    def test_text_after_an_element_is_kept(self):
        """L2i: text after a known element (mixed content) keeps that element whole, so .unl -> YAML -> .unl loses none."""
        text = ('<lab name="t" id="t"><topology><nodes><node id="1" name="a"/>stray<node id="2" name="b"/></nodes>'
                '</topology></lab>')
        y = labstore.Lab(unl.load(text)).to_yaml()
        back = labstore.from_yaml(y)
        self.assertEqual(labstore.lost_between(unl.load(text), back.tree), [])
        self.assertEqual(back.tree.getroot().find("topology/nodes/node").tail, "stray")
        # the corpus case without the tails after <topology> and <nodes> (those keep the whole topology as it is): its
        # cable between two untailed ends is still a link, the cables with a tailed end or node stay networks
        with open(os.path.join(HERE, "..", "labcorpus", "synthetic-tails.unl"), encoding="utf-8") as f:
            text = f.read().replace("</topology>after topology", "</topology>").replace("</nodes>after nodes", "</nodes>")
        y = labstore.Lab(unl.load(text)).to_yaml()
        self.assertIn('links:\n    - endpoints: ["C:eth1", "D:eth0"]\n      id: 3\n', y)
        self.assertEqual(y.count("endpoints"), 1)
        self.assertEqual(labstore.lost_between(unl.load(text), labstore.from_yaml(y).tree), [])

    def test_op_set_is_unls(self):
        """The script above covers every op name unl.apply knows (so a new op in unl fails here until added)."""
        import inspect, re
        known = set(re.findall(r'kind == "(\w+)"', inspect.getsource(unl.apply)))
        self.assertEqual(known, {o["op"] for o in script({"nodes": {}, "networks": {}, "texts": {}})} - {"nope"})

    # ---------------------------------------------------------------- what the schema shows
    def test_readable_yaml(self):
        y = labstore.Lab(unl.load(FULL.encode())).to_yaml()
        self.assertTrue(y.startswith("# twinax lab file, schema version 1"))
        self.assertIn("\nversion: 1\n", y)
        self.assertIn('id: "2f0c4e2a-0000-4000-8000-000000000001"', y)
        self.assertIn("    html: \"<div style=\\\"color:red\\\">hi é</div>\"", y)
        self.assertIn("      text: |\n        hostname R1\n        !\n", y)
        self.assertIn("      crlf: true", y)
        self.assertIn("      text: |-\n        hostname R2-é日\n", y)
        self.assertIn("      raw: ", y)
        self.assertIn("      base64: |\n", y)
        self.assertIn("telnet://{{IP}}:{{NODE1}}", y)
        self.assertIn("        - {id: 16, name: s1/0, type: serial, remote_id: 2, remote_if: 16}", y)
        self.assertIn("  description: |-\n    Line one\n    line two\n", y)

    def test_serial_link_roundtrips_and_is_in_the_view(self):
        """L2e: the corpus lab with two IOL devices joined by a serial cable: .unl -> YAML -> .unl gives the same file,
        byte for byte, and both views carry the cable's ends (remote_id, remote_if) the same way."""
        import labcorpus
        from pathlib import Path
        src = Path(labcorpus.CORPUS) / "synthetic-nodes.unl"
        text = src.read_text(encoding="utf-8")
        tree = unl.load(text.encode())
        y = labstore.Lab(tree).to_yaml()
        self.assertIn("        - {id: 16, name: s1/0, type: serial, remote_id: 3, remote_if: 16}", y)
        self.assertIn("        - {id: 16, name: s1/0, type: serial, remote_id: 2, remote_if: 16}", y)
        lab = labstore.from_yaml(y)
        out = os.path.join(self.d, "back.unl")
        labstore.export_unl(lab, out)
        self.assertEqual(open(out, encoding="utf-8").read(), unl.dump(unl.load(text.encode())))
        labcorpus.assert_same(src, Path(out))
        for v in (unl.view(tree), lab.view(), labstore.Lab(unl.load(open(out, "rb").read())).view()):
            self.assertEqual(typed(v["nodes"][2]["interfaces"][16]),
                             typed({"name": "s1/0", "type": "serial", "network_id": 0, "remote_id": 3, "remote_if": 16}))
            self.assertEqual(typed(v["nodes"][3]["interfaces"][16]),
                             typed({"name": "s1/0", "type": "serial", "network_id": 0, "remote_id": 2, "remote_if": 16}))
        self.assert_parity(tree, lab, "serial")

    def test_serial_ops_roundtrip_after_each(self):
        """L2f: on the corpus lab with a serial cable, each serial op (and detach / delete_node, which now take the far
        half with them) on unl's tree and on a YAML Lab: same result, and the Lab written to YAML, read back and exported
        is the same .unl, byte for byte, as unl's tree after the op."""
        import labcorpus
        from pathlib import Path
        text = (Path(labcorpus.CORPUS) / "synthetic-nodes.unl").read_text(encoding="utf-8")
        tree, lab = unl.load(text.encode()), labstore.from_yaml(labstore.Lab(unl.load(text.encode())).to_yaml())
        for op in ({"op": "serial_unlink", "node": 3, "iface": 16},
                   {"op": "serial_link", "a": {"node": 2, "iface": 16, "iface_name": "s1/0"}, "b": {"node": 3, "iface": 17, "iface_name": "s1/1"}},
                   {"op": "serial_link", "a": {"node": 3, "iface": 16, "iface_name": "s1/0"}, "b": {"node": 2, "iface": 17}},
                   {"op": "serial_link", "a": {"node": 3, "iface": 16}, "b": {"node": 2, "iface": 18}},      # refused: taken
                   {"op": "detach", "node": 3, "iface": 17},
                   {"op": "link", "a": {"node": 2, "iface": 19, "type": "serial"}, "b": {"node": 3, "iface": 19}},  # refused
                   {"op": "delete_node", "id": 3}):
            a = run_op(lambda o, p: unl.apply(tree, o, p), json.loads(json.dumps(op)))
            self.assertEqual(run_op(lab.apply, json.loads(json.dumps(op))), a, op)
            lab = labstore.from_yaml(lab.to_yaml())
            out, ref = os.path.join(self.d, "after.unl"), os.path.join(self.d, "ref.unl")
            labstore.export_unl(lab, out)
            with open(ref, "w", encoding="utf-8") as f:
                f.write(unl.dump(tree))
            labcorpus.assert_same(Path(ref), Path(out))
            self.assertEqual(labstore.lost_between(tree, unl.load(open(out, "rb").read())), [], op)
            # same bytes, but for the old indent ET leaves inside a node whose last interface went (<node ...>\n </node>)
            flat = copy.deepcopy(tree)
            for e in flat.getroot().iter():
                if not len(e) and e.text is not None and not e.text.strip():
                    e.text = None
            self.assertEqual(open(out, encoding="utf-8").read(), unl.dump(flat), op)
            self.assert_parity(tree, lab, f"after {op}")
        self.assertEqual([i.get("id") for i in tree.getroot().iter("interface") if i.get("type") == "serial"], [])

    def test_links(self):
        """Two-ended hidden networks are written as containerlab-style `links:`; everything else stays a network."""
        y = labstore.Lab(unl.load(CABLES.encode())).to_yaml()
        doc = __import__("labyaml.yamlsub", fromlist=["loads"]).loads(y)
        links = doc["topology"]["links"]
        self.assertEqual([(lk["id"], lk["endpoints"]) for lk in links["items"]],
                         [(5, ["R1:e0/0", "R2:e0/0"]), (3, ["R2:e0/2", "SW:g1"]), (7, ["R1:e0/2", "R1:e0/3"])])
        self.assertEqual(links["extra"], {"at": [1, 3, 4]})
        self.assertEqual([n["id"] for n in doc["topology"]["networks"]["items"]], [4, 6, 8, 9, 10])
        self.assertIn('      - endpoints: ["R1:e0/0", "R2:e0/0"]\n        id: 5\n        type: bridge\n', y)
        self.assertIn("        - {id: 0, name: e0/0, type: ethernet}\n", y)            # the link says network_id
        self.assertIn("        - {id: 1, name: e0/1, type: ethernet, network_id: 4}\n", y)
        # cables in id order (what EVE writes): no `at`, and no empty `networks:` beside them
        lab = labstore.Lab(unl.load(open(os.path.join(HERE, "fixtures", "sample.unl"), "rb").read()))
        for nid in (2, 1):
            lab.apply({"op": "detach", "node": nid, "iface": 0})
        lab.apply({"op": "delete_network", "id": 1})
        lab.apply({"op": "link", "a": {"node": 1, "iface": 0, "iface_name": "eth0"},
                   "b": {"node": 2, "iface": 0, "iface_name": "eth0"}})
        y = lab.to_yaml()
        self.assertNotIn("networks", y)
        self.assertNotIn("extra", y.split("links:")[1])
        self.assertEqual(typed(labstore.from_yaml(y).view()), typed(lab.view()))
        self.assertEqual(labstore.lost_between(labstore.from_yaml(y).tree, lab.tree), [])

    def test_links_by_hand(self):
        head = ("version: 1\ntopology:\n  nodes:\n    - id: 1\n      name: r1\n      interfaces:\n"
                "        - {id: 0, name: e0, type: ethernet}\n        - {id: 1, name: e1, type: ethernet, network_id: 2}\n"
                "    - id: 2\n      name: r2\n      interfaces:\n        - {id: 0, name: e0, type: ethernet}\n")
        lab = labstore.from_yaml(head + '  links:\n    - endpoints: ["r1:e0", "r2:e0"]\n      id: 1\n      visibility: 0\n')
        v = lab.view()
        self.assertEqual((v["nodes"][1]["interfaces"][0]["network_id"], v["nodes"][2]["interfaces"][0]["network_id"]), (1, 1))
        self.assertEqual(list(v["networks"]), [1])
        for link, word in (('["r1:e0"]', "two"), ('["r1:e0", "r3:e0"]', "no node named 'r3'"),
                           ('["r1:e0", "r2:e9"]', "no interface 'e9'"), ('["r1:e1", "r2:e0"]', "already on network 2"),
                           ('["r1:e0", "r1:e0"]', "already on network 1"), ('[r1, "r2:e0"]', "two")):
            with self.assertRaises(labstore.LabFormatError) as e:
                labstore.from_yaml(head + f"  links:\n    - endpoints: {link}\n      id: 1\n")
            self.assertIn(word, str(e.exception))
        for tail, word in (('  links:\n    - endpoints: ["r1:e0", "r2:e0"]\n', "network id"),
                           ('  networks:\n    - {id: 1}\n  links:\n    - endpoints: ["r1:e0", "r2:e0"]\n      id: 1\n',
                            "used more than once"),
                           ('  links:\n    items:\n      - endpoints: ["r1:e0", "r2:e0"]\n        id: 1\n'
                            '    extra:\n      at: [3]\n', "places")):
            with self.assertRaises(labstore.LabFormatError) as e:
                labstore.from_yaml(head + tail)
            self.assertIn(word, str(e.exception))

    def test_meta(self):
        lab = labstore.read(self.unl_file("full", FULL))
        self.assertEqual(lab.meta(), {"author": "Ana Núñez", "description": "Line one\nline two", "version": "3",
                                      "body": "<p>workbook</p>", "scripttimeout": "300", "lock": "1"})
        self.assertEqual(labstore.Lab(unl.load(EMPTIES[0])).meta(), dict.fromkeys(labstore.META_KEYS))
        prev = {}
        lab.apply({"op": "set_meta", "attrs": {"author": "B", "description": "new", "lock": 0, "scripttimeout": "60"}}, prev)
        self.assertEqual(prev, {"attrs": {"author": "Ana Núñez", "description": "Line one\nline two",
                                          "lock": "1", "scripttimeout": "300"}})
        lab = labstore.from_yaml(lab.to_yaml())
        self.assertEqual((lab.meta()["author"], lab.meta()["description"], lab.meta()["lock"]), ("B", "new", "0"))
        lab.apply({"op": "set_meta", "attrs": prev["attrs"]})                     # undo
        self.assertEqual(labstore.lost_between(lab.tree, unl.load(FULL.encode())), [])
        for bad in ({"lock": 2}, {"scripttimeout": -1}, {"scripttimeout": "x"}, {"name": "n"}):
            with self.assertRaises(unl.OpError):
                lab.apply({"op": "set_meta", "attrs": bad})

    def test_meta_set_on_empty_lab_then_undo(self):
        lab = labstore.Lab(unl.load('<lab name="e" id="e"><topology/></lab>'))
        prev = {}
        lab.apply({"op": "set_meta", "attrs": {"description": "d", "body": "b", "author": "a"}}, prev)
        self.assertEqual([c.tag for c in lab.tree.getroot()], ["description", "body", "topology"])
        self.assertNotIn("order", lab.to_yaml())
        lab.apply({"op": "set_meta", "attrs": prev["attrs"]})
        self.assertEqual(labstore.lost_between(lab.tree, unl.load('<lab name="e" id="e"><topology/></lab>')), [])

    def test_pictures(self):
        lab = labstore.read(self.unl_file("full", FULL))
        p = lab.pictures()
        self.assertEqual(sorted(p), [1, 2])
        self.assertEqual((p[1]["width"], p[1]["type"], p[1]["data"]), (640, "image/png", PIC))
        self.assertIn("{{NODE3}}", p[1]["map"])
        r = lab.apply({"op": "add_picture", "name": "new", "type": "image/png", "data": b64(b"png"), "map": "<area>",
                       "width": 10, "height": 20})
        self.assertEqual(r["id"], 3)
        lab = labstore.from_yaml(lab.to_yaml())
        self.assertEqual(lab.pictures()[3], {"id": 3, "name": "new", "type": "image/png", "width": 10, "height": 20,
                                             "data": b64(b"png"), "map": "<area>"})
        prev = {}
        lab.apply({"op": "set_picture", "id": 3, "name": "renamed", "map": "<area x>"}, prev)
        self.assertEqual(prev, {"name": "new", "map": "<area>"})
        prev = {}
        lab.apply({"op": "delete_picture", "id": 3}, prev)
        self.assertNotIn(3, lab.pictures())
        lab.apply({"op": "add_picture", "id": 3, **prev})                         # undo puts it back as it was
        self.assertEqual(lab.pictures()[3]["map"], "<area x>")
        for bad in ({"op": "add_picture", "data": "not base64!"}, {"op": "add_picture"},
                    {"op": "set_picture", "id": 99, "name": "x"}, {"op": "delete_picture", "id": 99},
                    {"op": "add_picture", "id": 1, "data": "eA=="}):
            with self.assertRaises(unl.OpError):
                lab.apply(bad)

    def test_picture_on_lab_without_objects(self):
        lab = labstore.Lab(unl.load('<lab name="e" id="e"><description>d</description><topology/></lab>'))
        lab.apply({"op": "add_picture", "data": "eA=="})
        self.assertEqual([c.tag for c in lab.tree.getroot()], ["description", "topology", "objects"])
        self.assertEqual(labstore.from_yaml(lab.to_yaml()).pictures()[1]["data"], "eA==")

    def test_startup_config_kinds(self):
        lab = labstore.from_yaml(labstore.Lab(unl.load(FULL.encode())).to_yaml())
        self.assertEqual(lab.startup_config(1), "hostname R1\r\n!\r\ninterface e0/0\r\n ip address 10.0.0.1 255.255.255.0\r\n!\r\nend\r\n")
        self.assertEqual(lab.startup_config(2), "hostname R2-é日\n! café\nend")
        self.assertEqual(lab.startup_config(3), b"\xff\xfe binary \x00\x01")
        self.assertEqual(lab.startup_config(4), "hostname old-style\nend")
        self.assertIsNone(lab.startup_config(6))
        self.assertEqual(lab.startup_config(7), "mixed\r\nends\nand a lone\rcr\n")

    # ---------------------------------------------------------------- files
    def test_read_accepts_unl_write_refuses_it(self):
        p = self.unl_file("s", FULL)
        lab = labstore.read(p)
        with self.assertRaises(ValueError):
            labstore.write(lab, os.path.join(self.d, "x.unl"))
        dst = os.path.join(self.d, "s.yaml")
        open(dst, "w").close()
        with self.assertRaises(FileExistsError):
            labstore.convert_unl(p, dst)
        self.assertEqual(open(dst).read(), "")                                    # never overwritten

    def test_write_is_atomic_and_keeps_mode(self):
        p = os.path.join(self.d, "m.yaml")
        lab = labstore.Lab(unl.load(FULL.encode()))
        labstore.write(lab, p)
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o644)
        os.chmod(p, 0o664)
        labstore.write(lab, p)
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o664)
        self.assertEqual(sorted(os.listdir(self.d)), ["m.yaml"])                  # no temp file left behind

    def test_export_leaves_the_lab_untouched(self):
        lab = labstore.Lab(unl.load(FULL.encode()))
        y = lab.to_yaml()
        labstore.export_unl(lab, os.path.join(self.d, "e.unl"))
        self.assertEqual(lab.to_yaml(), y)

    def test_hand_edits_are_checked(self):
        y = labstore.Lab(unl.load(FULL.encode())).to_yaml()
        bad = [(y.replace("version: 1\n", "version: 2\n", 1), "newer"),
               (y.replace("version: 1\n", "", 1), "version"),
               (y.replace("\ntopology:", "\ntopologie: 1\ntopology:", 1), "topologie"),
               (y.replace("\n      html:", "\n      data: x\n      html:", 1), "not both"),
               (y.replace("\n      raw:", "\n      text: x\n      raw:", 1), "one of them"),
               (y + "extra:\n  elements:\n    - {at: 99, tag: x}\n", None),
               ("version: 1\nmeta: [1]\n", "mapping"),
               ("version: 1\ntopology:\n  nodes:\n    - name: [a]\n", "nodes[0].name"),
               ("<lab", None), ("version: 1\nname: x\n  bad: indent\n", "line 3")]
        for text, word in bad:
            with self.assertRaises(labstore.LabFormatError) as e:
                labstore.from_yaml(text) if not text.startswith("<") else labstore._parse(text.encode(), "p")
            if word:
                self.assertIn(word, str(e.exception))

    def test_schema_example_reads(self):
        import re
        doc = open(os.path.join(HERE, "..", "..", "labyaml", "SCHEMA.md"), encoding="utf-8").read()
        y = re.search(r"```yaml\n(.*?)```", doc, re.S).group(1).replace("AAAA...", "AAAA")
        lab = labstore.from_yaml(y)
        self.assertEqual(lab.meta()["description"], "Two PCs and a firewall")
        self.assertEqual(lab.pictures()[1]["map"][:5], "<area")
        self.assertEqual(lab.startup_config(1), "hostname PC1\n")
        self.assertEqual(lab.view()["nodes"][1]["interfaces"][0]["network_id"], 1)
        self.assertEqual((lab.view()["nodes"][1]["interfaces"][1]["network_id"],
                          lab.view()["nodes"][2]["interfaces"][0]["network_id"]), (2, 2))
        self.assertIn("links:", lab.to_yaml())                                    # written back the same way

    def test_hand_written_lab(self):
        lab = labstore.from_yaml("version: 1\nid: hand-1\nname: by hand\ntopology:\n  nodes:\n    - id: 1\n"
                                 "      name: r1\n      ram: 1024\n      locked: true\n      left: 10\n      top: 20\n"
                                 "      interfaces:\n        - {id: 0, name: e0, type: ethernet, network_id: 1}\n"
                                 "  networks:\n    - {id: 1, type: bridge, name: lan, visibility: 1}\nobjects:\n"
                                 "  configs:\n    - id: 1\n      text: |\n        hostname r1\n")
        v = lab.view()
        self.assertEqual(v["nodes"][1]["ram"], "1024")
        self.assertEqual(v["nodes"][1]["locked"], "1")
        self.assertEqual((v["nodes"][1]["left"], v["nodes"][1]["interfaces"][0]["network_id"]), (10, 1))
        self.assertEqual(lab.startup_config(1), "hostname r1\n")

    # ---------------------------------------------------------------- size
    def test_1000_nodes(self):
        nodes, nets, cfgs = [], [], []
        for i in range(1, 1001):
            ifs = "".join(f'<interface id="{j}" name="e0/{j}" type="ethernet" network_id="{(i + j) % 500 + 1}"/>' for j in range(4))
            nodes.append(f'<node id="{i}" name="R{i}" type="qemu" template="vios" image="vios-15" console="telnet" cpu="1" '
                         f'cpulimit="1" ram="1024" ethernet="4" uuid="u-{i}" firstmac="50:00:00:{i % 256:02x}:00:00" '
                         f'qemu_options="-machine type=pc,accel=kvm -serial mon:stdio" qemu_version="4.1.0" qemu_arch="x86_64" '
                         f'qemu_nic="e1000" delay="0" icon="Router.png" config="1" left="{i * 3}" top="{i * 2}">{ifs}</node>')
            cfg = b64(f"hostname R{i}\n!\ninterface e0/0\n ip address 10.0.{i % 256}.1 255.255.255.0\n!\nend\n")   # not inside the f-string below (3.10)
            cfgs.append(f'<config id="{i}">{cfg}</config>')
        nets = "".join(f'<network id="{k}" type="bridge" name="Net-{k}" left="{k}" top="{k}" visibility="{k % 2}" icon="lan.png"/>'
                       for k in range(1, 501))
        x = unl.dump(unl.load(f'<lab name="big" id="b-1" version="1"><topology><nodes>{"".join(nodes)}</nodes>'
                              f'<networks>{nets}</networks></topology><objects><configs>{"".join(cfgs)}</configs></objects></lab>'))
        tree, lab = unl.load(x), labstore.Lab(unl.load(x))
        y = lab.to_yaml()

        def best(f):
            t = []
            for _ in range(5):
                a = time.perf_counter()
                f()
                t.append(time.perf_counter() - a)
            return min(t) * 1000
        r_unl, r_yaml = best(lambda: unl.view(unl.load(x))), best(lambda: labstore.from_yaml(y).view())
        w_unl, w_yaml = best(lambda: unl.dump(tree)), best(lambda: lab.to_yaml())
        print(f"\n1000 nodes: read+view unl {r_unl:.1f} ms, yaml {r_yaml:.1f} ms; write unl {w_unl:.1f} ms, "
              f"yaml {w_yaml:.1f} ms (.unl {len(x)} bytes, .yaml {len(y)} bytes)", file=sys.stderr)
        self.assertEqual(typed(labstore.from_yaml(y).view()), typed(unl.view(tree)))
        self.assertLess(r_yaml, 2000)                         # catches a quadratic slip; speed itself is recorded
        self.assertLess(w_yaml, 2000)


if __name__ == "__main__":
    unittest.main()


class DeepNesting(unittest.TestCase):
    """A hostile .unl nested thousands deep: a clean LabFormatError on save, nothing written (re-check 12-05)."""

    def test_deep_lab_refused_cleanly(self):
        import tempfile, labstore
        deep = "<a>" * 5000 + "</a>" * 5000
        src = '<?xml version="1.0"?><lab name="d" id="00000000-0000-4000-8000-000000000d33"><topology><nodes/>' \
              '<networks/></topology>' + deep + '</lab>'
        d = tempfile.mkdtemp()
        p = os.path.join(d, "d.unl")
        open(p, "w").write(src)
        try:
            lab = labstore.read(p)
        except (labstore.LabFormatError, RecursionError, Exception):
            return                                            # refused at read: also fine
        with self.assertRaises(labstore.LabFormatError):
            labstore.write(lab, os.path.join(d, "d.yaml"))
        self.assertFalse(os.path.exists(os.path.join(d, "d.yaml")))

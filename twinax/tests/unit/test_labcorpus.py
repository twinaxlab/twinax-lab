"""EVE removal, Part 1: the lab round-trip corpus. Every field a lab file can hold is in a case, the comparator sees a
one-byte change in each, and today's reader and writer (unl.py) lose nothing. Part 3 runs its YAML converter through
labcorpus.roundtrip()."""
import base64, os, pathlib, sys, tempfile, unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import labcorpus as LC
import unl

# Every attribute EVE CE 6.2 writes into a lab file (inventory section 23; names read from the reference platform's
# writer on 2026-12-05), plus the two twinax adds to a node (locked, z).
ATTRS = {
    "lab": "name id version author scripttimeout lock",
    "node": "id name type template image icon console cpu cpulimit ram ethernet serial nvram delay config firstmac uuid left top "
            "idlepc qemu_arch qemu_version qemu_nic qemu_options timos_line timos_license timos_config management_address locked z",
    "interface": "id name type network_id remote_id remote_if",
    "slot": "id module",
    "network": "id type name left top visibility icon",
    "textobject": "id name type",
    "picture": "id name type width height",
    "config": "id",
}
TEXTS = ("description", "body", "data", "map", "config")
NETWORK_TYPES = ["bridge", "ovs"] + [f"pnet{i}" for i in range(10)]


def all_facts():
    out = {}
    for case in LC.cases():
        for k, v in LC.facts(case).items():
            out.setdefault(k, []).append(v)
    return out


def values(facts, tag, attr):
    return {v for k, vs in facts.items() if LC.kind(k) == (tag, "@" + attr) for v in vs}


def tmp_unl(text):
    f = pathlib.Path(tempfile.mkdtemp()) / "x.unl"
    f.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return f


LAB = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<lab name="x" id="i" version="1">\n  <topology>\n    <nodes>\n'
       '      <node id="1" name="A" left="1" top="2">\n        <interface id="0" name="e0" network_id="1"/>\n      </node>\n'
       '    </nodes>\n  </topology>\n  <objects><configs><config id="1">%s</config></configs></objects>\n</lab>\n')


class Corpus(unittest.TestCase):
    def test_corpus_covers_every_attribute(self):
        facts = all_facts()
        kinds = {LC.kind(k) for k in facts}
        missing = [f"{tag}@{a}" for tag, names in ATTRS.items() for a in names.split() if (tag, "@" + a) not in kinds]
        self.assertEqual(missing, [], "attributes no corpus lab holds")
        self.assertEqual([t for t in TEXTS if not any(k == (t, "#text") for k in kinds)], [], "texts no corpus lab holds")
        self.assertEqual([t for t in NETWORK_TYPES if t not in values(facts, "network", "type")], [], "network types no corpus lab holds")
        self.assertLessEqual({"0", "1"}, values(facts, "network", "visibility"))
        self.assertLessEqual({"qemu", "iol", "dynamips", "vpcs", "docker"}, values(facts, "node", "type"))
        self.assertLessEqual({"telnet", "vnc", "rdp"}, values(facts, "node", "console"))
        self.assertLessEqual({"text", "square", "circle"}, values(facts, "textobject", "type"))
        self.assertLessEqual({"0", "1"}, values(facts, "lab", "lock"))
        self.assertLessEqual({"0", "1"}, values(facts, "node", "config"))
        self.assertLessEqual({"ethernet", "serial"}, values(facts, "interface", "type"))

    def test_corpus_holds_the_hard_contents(self):
        facts = all_facts()
        configs = [v for k, vs in facts.items() if LC.kind(k) == ("config", "#text") for v in vs]
        self.assertTrue(any(isinstance(c, bytes) and b"\r\n" in c for c in configs), "no config with CRLF")
        self.assertTrue(any(isinstance(c, bytes) and any(x > 127 for x in c) for c in configs), "no config with non-ASCII text")
        self.assertTrue(any(isinstance(c, bytes) and b"\x00" in c for c in configs), "no config that is not text at all")
        data = [v for k, vs in facts.items() if LC.kind(k) == ("data", "#text") for v in vs]
        self.assertTrue(any(isinstance(d, bytes) and d.startswith(b"<div") and b"customText" in d for d in data), "no base64 HTML text object")
        self.assertTrue(any(isinstance(d, bytes) and b"<svg" in d for d in data), "no shape")
        self.assertTrue(any(isinstance(d, bytes) and d.startswith(b"\x89PNG") for d in data), "no picture")
        maps = [v for k, vs in facts.items() if LC.kind(k) == ("map", "#text") for v in vs]
        self.assertTrue(any("<area" in m and "{{NODE1}}" in m for m in maps), "no picture map")
        bodies = [v for k, vs in facts.items() if LC.kind(k) == ("body", "#text") for v in vs]
        self.assertTrue(any("<h1>" in x for x in bodies), "no rich-text body")
        self.assertTrue(any(k.endswith("@custom_attr") for k in facts), "no attribute unknown to every tool")
        self.assertTrue(any("vendor_extension" in k for k in facts), "no element unknown to every tool")

    def test_corpus_has_each_family(self):
        names = [c.name for c in LC.cases()]
        self.assertGreaterEqual(len([n for n in names if n.startswith("synthetic-")]), 4)
        self.assertGreaterEqual(len([n for n in names if n.startswith("tests-")]), 3, "labs the live tests create")

    @unittest.skipUnless([c for c in LC.cases() if c.name.startswith("owner-")],
                         "the owner's labs are not in the corpus yet (copy them as labcorpus/owner-*.unl: see the Part 1 report)")
    def test_corpus_has_the_owners_labs(self):
        self.assertGreaterEqual(len([c for c in LC.cases() if c.name.startswith("owner-")]), 2)

    def test_every_case_is_a_lab_with_an_id(self):
        for case in LC.cases():
            with self.subTest(case.name):
                f = LC.facts(case)
                self.assertTrue(f.get("lab@id"), "no lab id")
                self.assertTrue(f.get("lab@name"))


class Comparator(unittest.TestCase):
    def test_comparator_sees_one_byte_change_in_every_field(self):
        """Review focus 4: for each fact of every synthetic case, one byte changed -> assert_same names that fact."""
        seen = 0
        for case in [c for c in LC.cases() if c.name.startswith("synthetic-")]:
            for key in LC.facts(case):
                root = ET.fromstring(case.read_bytes())
                path, _, part = key.rpartition("@") if "@" in key.rsplit("/", 1)[-1] else key.rpartition("#")
                el = dict(LC.walk(root))[path]
                if "@" in key.rsplit("/", 1)[-1]:
                    v = el.get(part)
                    el.set(part, (chr(ord(v[0]) ^ 1) + v[1:]) if v else "x")
                elif part == "tail":
                    el.tail = chr(ord(el.tail.strip()[0]) ^ 1) + el.tail.strip()[1:]
                else:
                    was = LC.facts(case)[key]
                    if isinstance(was, bytes):
                        el.text = base64.b64encode(bytes([was[0] ^ 1]) + was[1:]).decode()
                    else:
                        el.text = chr(ord(was[0]) ^ 1) + was[1:]
                other = tmp_unl(ET.tostring(root, encoding="utf-8"))
                with self.subTest(case=case.name, fact=key):
                    with self.assertRaises(AssertionError) as cm:
                        LC.assert_same(case, other)
                    self.assertIn(key, str(cm.exception))
                seen += 1
        self.assertGreater(seen, 300)

    def test_a_removed_and_an_added_element_are_seen(self):
        a = tmp_unl(LAB % "aGk=")
        root = ET.fromstring(a.read_bytes())
        node = root.find("topology/nodes/node")
        node.remove(node.find("interface"))
        ET.SubElement(node, "slot", {"id": "1", "module": "PA"})
        with self.assertRaises(AssertionError) as cm:
            LC.assert_same(a, tmp_unl(ET.tostring(root)))
        msg = str(cm.exception)
        self.assertIn("interface[0]@name: 'e0' != <absent>", msg)
        self.assertIn("slot[1]@module: <absent> != 'PA'", msg)

    def test_attribute_order_and_indentation_do_not_matter(self):
        a = tmp_unl(LAB % "aGk=")
        b = tmp_unl('<lab version="1" id="i" name="x"><topology><nodes><node top="2" left="1" name="A" id="1"><interface network_id="1" name="e0" id="0"></interface>'
                    '</node></nodes></topology><objects>\n\n<configs>\t<config id="1">aGk=</config></configs></objects></lab>')
        LC.assert_same(a, b)

    def test_sibling_order_does_not_matter_when_they_have_ids(self):
        two = '<lab name="x" id="i"><topology><nodes>%s</nodes></topology></lab>'
        n1, n2 = '<node id="1" name="A"/>', '<node id="2" name="B"/>'
        LC.assert_same(tmp_unl(two % (n1 + n2)), tmp_unl(two % (n2 + n1)))

    def test_base64_is_compared_decoded_and_byte_exact(self):
        crlf = base64.b64encode(b"line one\r\nline two\r\n").decode()
        wrapped = crlf[:10] + "\n        " + crlf[10:]
        LC.assert_same(tmp_unl(LAB % crlf), tmp_unl(LAB % wrapped))              # the same bytes, wrapped differently
        lf = base64.b64encode(b"line one\nline two\n").decode()
        with self.assertRaises(AssertionError) as cm:
            LC.assert_same(tmp_unl(LAB % crlf), tmp_unl(LAB % lf))
        self.assertIn("config[1]#text", str(cm.exception))

    def test_two_elements_with_one_id_are_both_kept(self):
        f = LC.facts(tmp_unl('<lab name="x" id="i"><topology><nodes><node id="1" name="A"/><node id="1" name="B"/></nodes></topology></lab>'))
        self.assertEqual(sorted(v for k, v in f.items() if k.endswith("@name") and "node" in k), ["A", "B"])

    def test_assert_same_lists_every_difference(self):
        a = tmp_unl(LAB % "aGk=")
        b = tmp_unl((LAB % "aGk=").replace('name="A"', 'name="B"').replace('left="1"', 'left="9"'))
        with self.assertRaises(AssertionError) as cm:
            LC.assert_same(a, b)
        self.assertIn("node[1]@name: 'A' != 'B'", str(cm.exception))
        self.assertIn("node[1]@left: '1' != '9'", str(cm.exception))


class RoundTrip(unittest.TestCase):
    def test_unl_roundtrip_today(self):
        """Today's reader and writer lose nothing of any corpus lab. A field lost here is listed by name, never hidden."""
        LC.roundtrip(lambda p: unl.load(p.read_bytes()), lambda t, p: p.write_text(unl.dump(t), encoding="utf-8"))

    def test_roundtrip_fails_on_a_writer_that_drops_a_field(self):
        def lossy(tree, p):
            for n in tree.getroot().iter("node"):
                n.attrib.pop("firstmac", None)
            p.write_text(unl.dump(tree), encoding="utf-8")
        with self.assertRaises(AssertionError) as cm:
            LC.roundtrip(lambda p: unl.load(p.read_bytes()), lossy)
        self.assertIn("@firstmac", str(cm.exception))
        self.assertIn("synthetic-nodes.unl", str(cm.exception))

    def test_roundtrip_runs_every_case(self):
        seen = []
        LC.roundtrip(lambda p: seen.append(p.name) or p.read_bytes(), lambda b, p: p.write_bytes(b))
        self.assertEqual(seen, [c.name for c in LC.cases()])
        self.assertGreaterEqual(len(seen), 7)


if __name__ == "__main__":
    unittest.main()

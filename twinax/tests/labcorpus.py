"""The lab round-trip corpus (EVE removal, Part 1): lab files that hold every field a lab can hold, and a comparator that
says whether two lab files hold the same lab.

    cases()             -> the corpus files (tests/labcorpus/*.unl): owner-* (the owner's labs), tests-* (labs the live
                           tests create, as EVE wrote them), synthetic-* (every attribute, network type, object and config)
    facts(path)         -> {fact: value}: every attribute, text and config of a lab file. Attribute order and indentation
                           do not count; base64 fields (<data>, <config>) are compared decoded, byte for byte
    assert_same(a, b)   -> AssertionError naming each fact that differs
    roundtrip(read, write) -> for every case: read it, write it to a new file, assert_same. A converter plugs in here
                           (Part 3: .unl -> YAML -> .unl must lose nothing)

A fact's name is its place in the file: lab/topology/nodes/node[1]@name, lab/objects/configs/config[1]#text. Siblings are
named by tag and id (so their order does not count); without an id, by tag and position.
"""
import base64, binascii, pathlib, tempfile
import xml.etree.ElementTree as ET

CORPUS = pathlib.Path(__file__).resolve().parent / "labcorpus"
BASE64 = {"data", "config"}                                 # EVE stores these as base64 of the real bytes


def cases():
    return sorted(CORPUS.glob("*.unl"))


def walk(root):
    """(path, element) for every element of a lab's tree."""
    def go(e, path):
        yield path, e
        seen = {}
        for c in e:
            name = f"{c.tag}[{c.get('id')}]" if c.get("id") is not None else c.tag
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:                              # a second one of the same name (two nodes with one id, two
                name += f"~{seen[name]}"                    # <item>s): kept apart, never one over the other
            yield from go(c, f"{path}/{name}")
    yield from go(root, root.tag)


def _text(e):
    t = e.text or ""
    if e.tag in BASE64 and len(e) == 0 and t.strip():
        try:
            return base64.b64decode("".join(t.split()), validate=True)
        except (binascii.Error, ValueError):
            return t
    if len(e):                                              # between child elements, white space is only layout
        return t.strip()
    return t


def facts(path):
    root = ET.fromstring(pathlib.Path(path).read_bytes())
    out = {}
    for p, e in walk(root):
        for k, v in e.attrib.items():
            out[f"{p}@{k}"] = v
        t = _text(e)
        if t not in ("", b""):
            out[f"{p}#text"] = t
        if (e.tail or "").strip():
            out[f"{p}#tail"] = e.tail.strip()
    return out


def kind(fact):
    """A fact's kind, whatever lab and id: lab/topology/nodes/node[7]@name -> ("node", "@name")."""
    last = fact.rsplit("/", 1)[-1]
    sep = "@" if "@" in last else "#"
    tag, _, part = last.rpartition(sep)
    return tag.split("[")[0].split("~")[0], sep + part


def _show(v):
    if v is _ABSENT:
        return "<absent>"
    r = repr(v)
    return r if len(r) <= 120 else r[:117] + "..."


_ABSENT = object()


def differences(a, b):
    fa, fb = facts(a), facts(b)
    return [f"{k}: {_show(fa.get(k, _ABSENT))} != {_show(fb.get(k, _ABSENT))}"
            for k in sorted(set(fa) | set(fb)) if fa.get(k, _ABSENT) != fb.get(k, _ABSENT) or type(fa.get(k, _ABSENT)) is not type(fb.get(k, _ABSENT))]


def assert_same(a, b):
    d = differences(a, b)
    if d:
        raise AssertionError(f"{pathlib.Path(a).name}: {len(d)} fact(s) differ\n  " + "\n  ".join(d))


def roundtrip(read, write):
    """Every case read and written again holds the same lab. All cases run; the error lists every loss of every case."""
    lost = []
    with tempfile.TemporaryDirectory() as d:
        for case in cases():
            out = pathlib.Path(d) / case.name
            try:
                write(read(case), out)
                assert_same(case, out)
            except AssertionError as e:
                lost.append(str(e))
            except Exception as e:                          # a reader or writer that cannot take a case has lost all of it
                lost.append(f"{case.name}: not converted: {type(e).__name__}: {e}")
    if lost:
        raise AssertionError(f"{len(lost)} of {len(cases())} corpus labs do not come back the same\n" + "\n".join(lost))

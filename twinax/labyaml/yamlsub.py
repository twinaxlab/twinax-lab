"""A small, safe YAML subset: what twinax's lab files need, nothing that can run code or build objects.

Read: block mappings and sequences, single-line flow mappings and sequences of scalars, plain / "double" / 'single'
quoted scalars, literal blocks (`|`, chomping `-`/`+`, indentation digit), comments. Plain scalars follow the YAML 1.2
core schema for null, true/false and integers; every other plain scalar (floats included) stays the exact text written.
Anything outside the subset (anchors, aliases, tags, folded `>` blocks, multi-line plain or quoted scalars, tabs as
indentation, duplicate keys) is refused with the line number, never guessed: a lab file is either read exactly or not
at all. Another tool's file may use anchors: loads(text, anchors=True) reads `&name`, `*name` and `<<`, each alias as a copy
of its own, up to ALIAS_ROOM values in all (a few aliases can stand for billions: final audit E-06).

Write: dumps() emits only that subset, so dumps -> loads gives back the same value; the output is also plain YAML
1.1/1.2 that other tools read the same way (the unit tests check it against PyYAML when it is installed).
"""
import json
import re
from itertools import accumulate

__all__ = ["loads", "dumps", "Flow", "YamlError"]


class YamlError(ValueError):
    pass


class Flow(dict):
    """A mapping the writer puts on one line: `{a: 1, b: x}` (interfaces, networks)."""


# ------------------------------------------------------------------ writing
_RESERVED = {"true", "false", "yes", "no", "on", "off", "y", "n", "null", "~"}
_PLAIN_VAL = re.compile(r"[A-Za-z_](?:[A-Za-z0-9_./ -]*[A-Za-z0-9_./-])?\Z")
_PLAIN_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*\Z")
# characters YAML does not allow raw (or that some readers treat as line breaks): always escaped in "..."
_UNSAFE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f  ﻿￾￿\ud800-\udfff]")
_BLOCK_BAD = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f  ﻿￾￿\ud800-\udfff]")


def _int_text(s):
    """True when s is exactly how Python prints some int (then it is written bare and reads back as that int). Longer
    than 18 characters it is written quoted: Python's int <-> text has a length limit, and a lab's numbers are short."""
    if not s or len(s) > 18 or not s.isascii():
        return False
    t = s[1:] if s[0] == "-" else s
    return t.isdigit() and str(int(s)) == s


def _dq(s):
    out = json.dumps(s, ensure_ascii=False)
    if _UNSAFE.search(out):
        out = _UNSAFE.sub(lambda m: "\\u%04x" % ord(m.group()), out)
    return out


_MEMO, _MEMO_KEY = {}, {}                                    # lab files repeat their values a lot (types, sizes, icons)


def _scalar(v, key=False):
    if type(v) is str:
        memo = _MEMO_KEY if key else _MEMO
        r = memo.get(v)
        if r is None:
            if len(memo) > 50000:
                memo.clear()
            r = memo[v] = _scalar_new(v, key)
        return r
    return _scalar_new(v, key)


def _scalar_new(v, key):
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, int):
        return str(v)
    if not isinstance(v, str):
        raise YamlError(f"cannot write a {type(v).__name__}")
    if key:
        return v if _PLAIN_KEY.match(v) and v.lower() not in _RESERVED else _dq(v)
    if _int_text(v) or (_PLAIN_VAL.match(v) and v.lower() not in _RESERVED):
        return v
    return _dq(v)


def _block_ok(s):
    # whitespace only (indent text kept from a .unl): quoted, so it shows and an editor that trims lines cannot change it
    return "\n" in s and "\r" not in s and s.strip() != "" and not _BLOCK_BAD.search(s)


def _emit_str(prefix, s, col, out):
    """`prefix` is the line up to and including `key:`; col is that key's column."""
    if not _block_ok(s):
        out.append(prefix + " " + _scalar(s))
        return
    chomp = "-" if not s.endswith("\n") else ("+" if s.endswith("\n\n") or s == "\n" else "")
    lines = s.split("\n")
    if s.endswith("\n"):
        lines.pop()
    ind = " " * (col + 2)
    head = "|2" if lines[0][:1] in ("", " ") else "|"    # leading blank/space: the indentation must be stated
    out.append(prefix + " " + head + chomp)
    out.extend(ind + ln if ln else "" for ln in lines)


def _flow(d):
    return "{" + ", ".join(_scalar(k, True) + ": " + _scalar(v) for k, v in d.items()) + "}"


def _emit_value(prefix, v, col, out):
    if isinstance(v, Flow):
        out.append(prefix + " " + _flow(v))
    elif isinstance(v, dict):
        if not v:
            out.append(prefix + " {}")
        else:
            out.append(prefix)
            _emit_map(v, col + 2, out)
    elif isinstance(v, list):
        if not v:
            out.append(prefix + " []")
        elif all(not isinstance(x, (dict, list)) and not (isinstance(x, str) and "\n" in x) for x in v) \
                and sum(len(str(x)) for x in v) < 80:
            out.append(prefix + " [" + ", ".join(_scalar(x) for x in v) + "]")
        else:
            out.append(prefix)
            _emit_seq(v, col + 2, out)
    elif isinstance(v, str):
        _emit_str(prefix, v, col, out)
    else:
        out.append(prefix + " " + _scalar(v))


def _emit_map(d, col, out, lead=None):
    pad = " " * col
    for k, v in d.items():
        p = (lead if lead is not None else pad) + _scalar(k, True) + ":"
        lead = None
        if type(v) is str and "\n" not in v:                 # most values: one line, no block to decide on
            out.append(p + " " + _scalar(v))
        else:
            _emit_value(p, v, col, out)


def _emit_seq(lst, col, out):
    dash = " " * col + "- "
    for x in lst:
        if isinstance(x, Flow):
            out.append(dash + _flow(x))
        elif isinstance(x, dict):
            if x:
                _emit_map(x, col + 2, out, lead=dash)
            else:
                out.append(dash + "{}")
        elif isinstance(x, list):
            raise YamlError("lists of lists are not written")
        else:
            out.append(dash + _scalar(x))           # strings with line breaks come out "quoted" here


def dumps(doc, header=None):
    if not isinstance(doc, dict):
        raise YamlError("the document must be a mapping")
    out = [header] if header else []
    _emit_map(doc, 0, out)
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ reading
# No pattern on the reader's path may try every split of a run of spaces (a 1 MB line would take hours): a key is found
# with str.find, and a plain flow item or key ends on a character that is not a space, so where it ends is never a guess.
_KEY_HEAD = re.compile(r'[^\s\-?:,\[\]{}#&*!|>\'"%@`]|-[^\s:#]')
_SP = re.compile(" *")
_REFUSED = ("&", "*", "!", "%", "@", "`")                     # what a plain value never starts with
_MAX_DIGITS = 4000                                            # a bare whole number longer than this is refused (quote it)
_DQ = re.compile(r'"((?:[^"\\]|\\.)*)"')
_SQ = re.compile(r"'((?:[^']|'')*)'(?!')")   # a quote followed by a quote is an escaped one, never the end
_DQ_END, _SQ_END = re.compile(r'(?:[^"\\]|\\.)*"'), re.compile(r"(?:[^']|'')*'(?!')")     # a later line that holds the end
_ESC = re.compile(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)")
_ESC1 = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r",
         "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0", "L": " ", "P": " "}
_INT = re.compile(r"[-+]?[0-9]+\Z")
# (an item's leading spaces are skipped before _FLOW_ITEM: with ` *` in front, the empty item made it quadratic)
_FLOW_ITEM = re.compile(r'(?:"((?:[^"\\]|\\.)*)"|\'((?:[^\']|\'\')*)\'|([^ ,{}\[\]"\'](?:[^,{}\[\]]*[^ ,{}\[\]])?|)) *([,}\]])')
_FLOW_KEY = re.compile(r' *(?:"((?:[^"\\]|\\.)*)"|\'((?:[^\']|\'\')*)\'|([^\s,{}\[\]:"\'](?:[^,{}\[\]:]*[^,{}\[\]: ])?)) *: +')
# the common line and the common {...} item, read in one step (anything else takes the general path)
_FAST_VAL = r'(-?[0-9]{1,%d}|[A-Za-z_](?:[A-Za-z0-9_./ -]*[A-Za-z0-9_./-])?|"[^"\\\x00-\x1f]*")' % _MAX_DIGITS
_FAST = re.compile(r"([A-Za-z_][A-Za-z0-9_.-]*): " + _FAST_VAL + r"\Z")
_FAST_ITEM = re.compile(r"([A-Za-z_][A-Za-z0-9_.-]*): " + _FAST_VAL + r"(, |\})")
_FAST_FLOW = re.compile(r"\{(?:[A-Za-z_][A-Za-z0-9_.-]*: " + _FAST_VAL + r", )*[A-Za-z_][A-Za-z0-9_.-]*: "
                        + _FAST_VAL + r"\}\Z")
_RUNS = {}


def _runs(col):
    """For a mapping at column col: a run of `key: value` lines in the writer's form, and one such line."""
    r = _RUNS.get(col)
    if r is None:
        one = " {%d}([A-Za-z_][A-Za-z0-9_.-]*): %s\n" % (col, _FAST_VAL)
        r = _RUNS[col] = (re.compile("(?:" + one + ")+"), re.compile(one))
    return r


_WORDS = {"null": None, "Null": None, "NULL": None, "true": True, "True": True, "TRUE": True,
          "false": False, "False": False, "FALSE": False}
_LIT = re.compile(r"\|(?:([1-9])([+-])?|([+-])([1-9])?)? *(?:#.*)?\Z")


def _unescape(body):
    if "\\" not in body:
        return body

    def one(m):
        e = m.group(1)
        if len(e) > 1:
            return chr(int(e[1:], 16))
        if e not in _ESC1:
            raise YamlError(f"unknown escape \\{e}")
        return _ESC1[e]
    s = _ESC.sub(one, body)
    if re.search("[\ud800-\udfff]", s):                 # 😀 written as two escapes
        s = s.encode("utf-16", "surrogatepass").decode("utf-16", "surrogatepass")
    return s


def _plain(s):
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT.match(s):
        if len(s) - (s[0] in "+-") > _MAX_DIGITS:
            raise YamlError(f"a whole number of more than {_MAX_DIGITS} digits: write it in quotes")
        return int(s)
    return s


def _after_colon(ln, j):
    """Where the value starts when ln[j:] is `[ ]*:` then spaces or the end of the line; -1 otherwise."""
    j = len(ln) - len(ln[j:].lstrip(" "))
    if ln[j:j + 1] != ":" or ln[j + 1:j + 2] not in ("", " "):
        return -1
    return len(ln) - len(ln[j + 1:].lstrip(" "))


def _key(ln, col):
    """(key, where its value starts) when ln holds `key:` at col (then spaces or the end), else None."""
    c = ln[col:col + 1]
    if c in ('"', "'"):
        m = (_DQ if c == '"' else _SQ).match(ln, col)
        if not m:
            return None
        end = _after_colon(ln, m.end())
        if end < 0:
            return None
        return (_unescape(m.group(1)) if c == '"' else m.group(1).replace("''", "'")), end
    if not _KEY_HEAD.match(ln, col):
        return None
    j = ln.find(":", col)                                     # a plain key holds no ':' and no '#'
    if j < 0 or ln.find("#", col, j) >= 0:
        return None
    end = _after_colon(ln, j)
    return (ln[col:j].rstrip(" "), end) if end >= 0 else None


ALIAS_ROOM = 200_000
_ANCHOR, _ALIAS = re.compile(r"&([A-Za-z0-9_.-]+)(?: +|\Z)"), re.compile(r"\*([A-Za-z0-9_.-]+) *(?: #.*)?\Z")


def expand(o, room=None):
    """`o` with every shared part copied and its `<<` merged; YamlError past ALIAS_ROOM values (a long text counts for more)."""
    room = [ALIAS_ROOM] if room is None else room
    room[0] -= 1 + (len(o) // 64 if isinstance(o, str) else 0)
    if room[0] < 0:
        raise YamlError("its aliases stand for more than a lab file can hold")
    if isinstance(o, list):
        return [expand(v, room) for v in o]
    if not isinstance(o, dict):
        return o
    more, own = {}, {k: expand(v, room) for k, v in o.items() if k != "<<"}
    for src in o["<<"] if isinstance(o.get("<<"), list) else [o["<<"]] if "<<" in o else []:
        if not isinstance(src, dict):
            raise YamlError("`<<` takes a mapping")
        for k, v in expand(src, room).items():
            more.setdefault(k, v)
    return {**more, **own}


class _Reader:
    def __init__(self, text, anchors=False):
        self.anchors = {} if anchors else None               # name -> its value; None: refused (a lab file of twinax's own)
        if text.startswith("﻿"):
            text = text[1:]
        self.text = text.replace("\r\n", "\n").replace("\r", "\n")
        self.lines = self.text.split("\n")
        if self.lines and self.lines[-1] == "":
            self.lines.pop()
        # the document's end line `...` (every template of the old platform has one: their import and the move-in refused them, audit
        # 12-13 D1-03); only blank lines and comments may follow it. A column-0 line is never inside a block value
        end = next((k for k, ln in enumerate(self.lines) if ln.rstrip() == "..."), None)
        if end is not None:
            rest = next((k for k in range(end + 1, len(self.lines)) if self.lines[k].strip() and
                         not self.lines[k].lstrip().startswith("#")), None)
            if rest is not None:
                raise YamlError(f"line {rest + 1}: one document only (text after its end `...`)")
            del self.lines[end:]
        self.cum = None                                      # where each line starts in self.text (made when needed)
        self.i = 0
        self.started = False                                  # a leading `---` is allowed before the content

    def err(self, msg, i=None):
        return YamlError(f"line {(self.i if i is None else i) + 1}: {msg}")

    def skip(self):
        """Move to the next line that holds something; return its indentation (None at the end)."""
        lines, n = self.lines, len(self.lines)
        while self.i < n:
            ln = lines[self.i]
            s = ln.lstrip(" ")
            if not s or s[0] == "#" or (not self.started and ln.rstrip() == "---"):
                self.i += 1
                continue
            if s[0] == "\t":
                raise self.err("tabs cannot indent")
            self.started = True
            return len(ln) - len(s)
        return None

    @staticmethod
    def is_dash(ln, col):
        return ln[col:col + 1] == "-" and ln[col + 1:col + 2] in ("", " ")

    def block(self, col):
        ln = self.lines[self.i]
        if self.is_dash(ln, col):
            return self.seq(col)
        if _key(ln, col):
            return self.map(col)
        v = self.inline(ln[col:], col)
        self.i += 1
        return v

    @staticmethod
    def _folded(d, folds):
        for k, parts in folds.items():
            d[k] = _plain("".join(parts))
        return d

    def map(self, col):
        d = {}
        lines, n, fast = self.lines, len(self.lines), _FAST.match
        scalar = False                                        # the last key had its value on its own line
        last = None                                           # (key, text) of the last value when it is plain text
        folds = {}                                            # key -> the lines of a plain text folded over several
        while True:
            i = start = self.i                                # (skip(), inlined: this loop is the reader's hot path)
            while i < n:
                ln = lines[i]
                s = ln.lstrip(" ")
                if s and s[0] != "#" and (self.started or ln.rstrip() != "---"):
                    break
                i += 1
            self.i = i
            if i >= n:
                return self._folded(d, folds)
            if s[0] == "\t":
                raise self.err("tabs cannot indent")
            self.started = True
            c = len(ln) - len(s)
            if c < col:
                return self._folded(d, folds)
            if c > col:
                if scalar and last is not None and not _key(ln, c) and not any(g.strip(" ") for g in lines[start:i]):
                    # plain text folded over the lines below its key, as the old platform's templates write long options (audit
                    # 12-13, D1-03): a line break reads as a space, each empty line as a line feed (YAML's folding)
                    k, raw = last
                    h = s.find(" #")
                    # the parts are gathered and joined once, where the map ends (a copy of the whole text for each line made
                    # 1.2 MB of it take 8 s: audit 46); `raw` stays the first line, only `k` tells the parts apart
                    folds.setdefault(k, [raw]).append(("\n" * (i - start) if i > start else " ") + (s if h < 0 else s[:h]).rstrip(" "))
                    if h >= 0:
                        last = None                           # a comment ends it
                    self.i = i + 1
                    continue
                raise self.err("a value cannot go on over several lines here (use \"...\" or |)" if scalar
                               else "indentation is off")
            m = fast(ln, col)
            if m:                                             # `key: value` as the writer writes it
                if self.cum is None:
                    self.cum = [0, *accumulate(map(len, lines))]
                run, pair = _runs(col)
                at = self.cum[i] + i
                r = run.match(self.text, at)                  # the lines after it of the same form, in one step
                if r is not None:
                    got = pair.findall(self.text, at, r.end())
                else:                                         # (a line the reader rewrote: "- a: 1")
                    got = [(m.group(1), m.group(2))]
                for k, v in got:
                    if k in d:
                        raise self.err(f"key {k!r} given twice")
                    c0 = v[0]
                    d[k] = v[1:-1] if c0 == '"' else int(v) if (c0 == "-" or c0.isdigit()) else _WORDS.get(v, v)
                self.i = i + len(got)
                scalar = True
                k, v = got[-1]
                last = None if v[0] == '"' else (k, v)
                continue
            scalar = False
            m = _key(ln, col)
            if not m:
                raise self.err("expected `key: value`")
            k, end = m
            if k in d:
                raise self.err(f"key {k!r} given twice")
            rest, name = self._anchor(ln[end:])
            if not rest or rest[0] == "#":
                self.i += 1
                c2 = self.skip()
                if c2 is not None and (c2 > col or (c2 == col and self.is_dash(self.lines[self.i], col))):
                    d[k] = self.block(c2)
                else:
                    d[k] = None
            elif rest[0] == "|":
                d[k] = self.literal(rest, col)
            else:
                d[k] = self.inline(rest, col)
                self.i += 1
                scalar = True
                last = None if name or rest[0] in "\"'{[*" or " #" in rest else (k, rest.rstrip(" "))
            if name:
                self.anchors[name] = d[k]

    def seq(self, col):
        out = []
        scalar = False                                        # the last item was a one-line value
        while True:
            c = self.skip()
            if c is None or c < col:
                return out
            ln = self.lines[self.i]
            if c > col:
                raise self.err("a value cannot go on over several lines here" if scalar else "indentation is off")
            if not self.is_dash(ln, col):
                return out
            rest, name = self._anchor(ln[col + 1:].lstrip(" "))
            scalar = False
            if name:
                if rest and rest[0] != "#" and (self.is_dash(rest, 0) or _key(rest, 0)):
                    raise self.err("write the item below its anchor")      # there `&x` names the key, not the item
                if rest and rest[0] == "|":
                    v = self.literal(rest, col)
                elif rest and rest[0] != "#":
                    v = self.inline(rest, col)
                    self.i += 1
                    scalar = True
                else:
                    self.i += 1
                    c2 = self.skip()
                    v = self.block(c2) if c2 is not None and c2 > col else None
                self.anchors[name] = v
                out.append(v)
                continue
            if not rest or rest[0] == "#":
                self.i += 1
                c2 = self.skip()
                out.append(self.block(c2) if c2 is not None and c2 > col else None)
                continue
            if rest[0] == "|":
                out.append(self.literal(rest, col))
                continue
            if rest[0] == "{":                                # "- {a: 1}": one line, read as it is
                out.append(self.flow_map(rest))
                self.i += 1
                scalar = True
                continue
            ln = ln[:col] + " " + ln[col + 1:]           # "- a: 1" reads as a mapping at the column of "a"
            self.lines[self.i] = ln
            c2 = len(ln) - len(ln.lstrip(" "))
            if self.is_dash(ln, c2) or _key(ln, c2):
                out.append(self.block(c2))
                scalar = False
            else:
                out.append(self.inline(ln[c2:], col))
                self.i += 1
                scalar = True

    def _anchor(self, s):
        """(what follows `&name `, name) when the value starts with an anchor, else (s, None)."""
        m = _ANCHOR.match(s) if self.anchors is not None and s[:1] == "&" else None
        return (s[m.end():], m.group(1)) if m else (s, None)

    def _alias(self, s):
        m = _ALIAS.match(s)
        if not m or m.group(1) not in self.anchors:
            raise self.err(f"no anchor for {s[:40]!r} above it")
        return self.anchors[m.group(1)]

    def _flow_item(self, v):
        """A plain value inside {...} or [...]."""
        if v[:1] in _REFUSED if self.anchors is None else v[:1] in _REFUSED[2:]:
            raise self.err("anchors, aliases and tags are not supported")
        if self.anchors is None or v[:1] not in ("&", "*"):
            return _plain(v)
        if v[0] == "*":
            return self._alias(v)
        v, name = self._anchor(v)
        if not name or v[:1] in ("&", "*"):
            raise self.err("cannot read this anchor")
        if v[:1] in ('"', "'"):
            m = (_DQ if v[0] == '"' else _SQ).fullmatch(v)
            if not m:
                raise self.err("cannot read this anchor")
            v = _unescape(m.group(1)) if v[0] == '"' else m.group(1).replace("''", "'")
        else:
            v = _plain(v)
        self.anchors[name] = v
        return v

    def _tail(self, s):
        s = s.lstrip(" ")
        if s and s[0] != "#":
            raise self.err(f"unexpected text after the value: {s[:20]!r}")

    def _quoted_on(self, s, q):
        """Quoted text that goes on over the lines below (the old platform's templates), folded as YAML does: a line break reads
        as a space, each empty line as a line feed, a `\\` ending a line joins it to the next. self.i ends on its last line."""
        ends, i, blanks = _DQ_END if q == '"' else _SQ_END, self.i, 0
        parts = [s.rstrip(" \t")]              # joined once: each line is looked at once, not all of them again (D-N3)
        while True:
            i += 1
            if i >= len(self.lines):
                raise self.err(f"unterminated {q}...{q}")
            t = self.lines[i].strip(" \t")
            if not t:
                blanks += 1
                continue
            if q == '"' and (len(parts[-1]) - len(parts[-1].rstrip("\\"))) % 2:
                parts[-1] = parts[-1][:-1]                    # an escaped line break: nothing between
                parts += ["\n" * blanks, t]
            else:
                parts += ["\n" * blanks if blanks else " ", t]
            blanks = 0
            if ends.match(t):
                self.i = i
                return "".join(parts)

    def inline(self, s, col):
        c = s[:1]
        if c == '"':
            m = _DQ.match(s)
            if not m:
                s = self._quoted_on(s, '"')
                m = _DQ.match(s)
            self._tail(s[m.end():])
            return _unescape(m.group(1))
        if c == "'":
            m = _SQ.match(s)
            if not m:
                s = self._quoted_on(s, "'")
                m = _SQ.match(s)
            self._tail(s[m.end():])
            return m.group(1).replace("''", "'")
        if c == "{":
            return self.flow_map(s)
        if c == "[":
            return self.flow_seq(s)
        if c == ">":
            raise self.err("folded > blocks are not supported: use |")
        if c == "*" and self.anchors is not None:
            return self._alias(s)
        if c and c in _REFUSED:
            raise self.err("anchors, aliases and tags are not supported")
        if c == "|":
            raise self.err("a | block must follow a key")
        h = s.find(" #")
        if h >= 0:
            s = s[:h]
        return _plain(s.rstrip(" "))

    def flow_map(self, s):
        if _FAST_FLOW.match(s):
            d = {}                                            # the writer's own form: no general parse
            for k, v, _ in _FAST_ITEM.findall(s, 1):
                if k in d:
                    raise self.err(f"key {k!r} given twice")
                c0 = v[0]
                d[k] = v[1:-1] if c0 == '"' else int(v) if (c0 == "-" or c0.isdigit()) else _WORDS.get(v, v)
            return d
        d, pos = {}, 1
        if s[1:].lstrip(" ").startswith("}"):
            self._tail(s[s.index("}") + 1:])
            return d
        while True:
            m = _FLOW_KEY.match(s, pos)
            if not m:
                raise self.err("cannot read this {...} mapping (one line, `key: value` items)")
            k = m.group(3) if m.group(3) is not None else (
                _unescape(m.group(1)) if m.group(1) is not None else m.group(2).replace("''", "'"))
            if m.group(3) and k[0] in _REFUSED:
                raise self.err("anchors, aliases and tags are not supported")
            v = _FLOW_ITEM.match(s, m.end())
            if not v or v.group(4) == "]":
                raise self.err("cannot read this {...} mapping (one line, `key: value` items)")
            if k in d:
                raise self.err(f"key {k!r} given twice")
            d[k] = (_unescape(v.group(1)) if v.group(1) is not None else
                    v.group(2).replace("''", "'") if v.group(2) is not None else self._flow_item(v.group(3)))
            pos = v.end()
            if v.group(4) == "}":
                self._tail(s[pos:])
                return d

    def flow_seq(self, s):
        out, pos = [], 1
        if s[1:].lstrip(" ").startswith("]"):
            self._tail(s[s.index("]") + 1:])
            return out
        while True:
            v = _FLOW_ITEM.match(s, _SP.match(s, pos).end())
            if not v or v.group(4) == "}":
                raise self.err("cannot read this [...] list (one line, plain or quoted items)")
            out.append(_unescape(v.group(1)) if v.group(1) is not None else
                       v.group(2).replace("''", "'") if v.group(2) is not None else self._flow_item(v.group(3)))
            pos = v.end()
            if v.group(4) == "]":
                self._tail(s[pos:])
                return out

    def literal(self, head, col):
        m = _LIT.match(head)
        if not m:
            raise self.err("cannot read this | block header")
        digit = m.group(1) or m.group(4)
        chomp = m.group(2) or m.group(3) or ""
        lines, n = self.lines, len(self.lines)
        j = self.i + 1
        ind = col + int(digit) if digit else None
        body = []
        while j < n:
            ln = lines[j]
            s = ln.lstrip(" ")
            sp = len(ln) - len(s)
            if not s:                                         # blank (spaces only)
                body.append(ln[ind:] if ind is not None and len(ln) > ind else "")
                j += 1
                continue
            if ind is None:
                if sp <= col:
                    break
                ind = sp
            if sp < ind:
                break
            body.append(ln[ind:])
            j += 1
        self.i = j
        last = -1
        for k in range(len(body) - 1, -1, -1):
            if body[k]:
                last = k
                break
        if last < 0:
            return "\n" * len(body) if chomp == "+" else ""
        text = "\n".join(body[:last + 1])
        if chomp == "-":
            return text
        if chomp == "+":
            return text + "\n" + "\n" * (len(body) - last - 1)
        return text + "\n"


def loads(text, anchors=False):
    r = _Reader(text, anchors)
    try:
        c = r.skip()
        if c is None:
            return None
        if c != 0:
            raise r.err("the document must start at the first column")
        v = r.block(0)
        if r.skip() is not None:
            raise r.err("unexpected text after the document")
        return expand(v) if r.anchors else v
    except YamlError as e:
        if str(e).startswith("line "):
            raise
        raise r.err(str(e)) from None                         # found below the reader (a number, an escape): say where

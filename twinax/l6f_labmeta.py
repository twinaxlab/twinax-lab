"""A lab's details (brief L6f, inventory #41-#43): author, description, version, the rich-text body (the lab's
page), the script timeout and the lock. Pure: what is allowed and how it is written; the edit itself is the lab op
`set_meta` (labstore.Lab.apply), sent through l6f_ops so every editor and the undo see it like any other change.

  author, version      one line each (200 and 64 characters at most)
  description          plain text (8000 characters at most)
  body                 HTML, kept to a safe set of tags (headings, paragraphs, lists, emphasis, links, code, tables);
                       anything else (scripts, styles, event handlers, frames, forms) is taken out, its text kept
  scripttimeout        seconds a device's config script may take at boot (default: 300); 0 to 86400
  lock                 1: the lab is read only (devices still start and stop); 0 or absent: editable
"""
import html
import html.parser
import re

DEFAULT_SCRIPT_TIMEOUT = 300           # used when a lab says nothing
MAX_TIMEOUT = 86400
LIMITS = {"author": 200, "version": 64, "description": 8000}
MAX_BODY = 1 << 20
LOCKED = "The lab is locked: unlock it in Lab, Lock lab."   # the sentence the app already knows (errors.test.js)


class Bad(ValueError):
    pass


# ---------------------------------------------------------------- the body's HTML
KEEP = {"p", "br", "b", "strong", "i", "em", "u", "s", "strike", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "a",
        "code", "pre", "blockquote", "hr", "span", "div", "table", "thead", "tbody", "tr", "th", "td", "sub", "sup", "small"}
VOID = {"br", "hr"}
DROP_WITH_TEXT = {"script", "style", "iframe", "object", "template", "noscript", "svg", "math", "head", "title"}
DROP_VOID = {"embed", "img", "input", "link", "meta", "base", "source", "track", "param", "area", "col", "wbr", "keygen"}
SAFE_HREF = re.compile(r"^(https?:|mailto:|telnet:|ssh:|#|/)", re.I)


class _Clean(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.open, self.skip = [], [], 0

    def handle_starttag(self, tag, attrs):
        if tag in DROP_VOID:                                     # an element with no end tag is dropped by itself: counted as
            return                                               # a region it hid all that followed it (Codex part 3, B26)
        if self.skip or tag in DROP_WITH_TEXT:
            if tag in DROP_WITH_TEXT:
                self.skip += 1
            return
        if tag not in KEEP:
            return
        extra = ""
        if tag == "a":
            href = dict(attrs).get("href") or ""
            href = "".join(ch for ch in href if ch >= " ").strip()
            if SAFE_HREF.match(href):
                extra = f' href="{html.escape(href, quote=True)}" rel="noopener noreferrer" target="_blank"'
        if tag in ("td", "th"):
            for k in ("colspan", "rowspan"):
                v = dict(attrs).get(k)
                if v and str(v).isascii() and str(v).isdigit() and 0 < int(v) < 100:   # "²" passes isdigit(), not int()
                    extra += f' {k}="{int(v)}"'
        self.out.append(f"<{tag}{extra}>")
        if tag not in VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag in DROP_WITH_TEXT:                           # <svg/> has no text to drop: what follows it is kept
            return
        self.handle_starttag(tag, attrs)
        if tag in self.open and tag not in VOID and self.open[-1] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in DROP_WITH_TEXT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag not in self.open:
            return
        while self.open:                                    # closes what was left open inside it, as a browser would
            t = self.open.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(data, quote=False))

    def result(self):
        self.close()
        return "".join(self.out) + "".join(f"</{t}>" for t in reversed(self.open))


def sanitize_body(text):
    """The body's HTML with only the safe tags and attributes; text is kept, escaped where needed."""
    c = _Clean()
    c.feed(str(text or ""))
    return c.result()


# ---------------------------------------------------------------- checking a set_meta
def check_meta(attrs):
    """set_meta's attrs, checked and in their stored form. None stays None (it removes the value: an undo of a first set).
    Raises Bad with the sentence."""
    if not isinstance(attrs, dict) or not attrs:
        raise Bad("nothing to change")
    out = {}
    for k, v in attrs.items():
        if v is None:
            out[k] = None
        elif k in LIMITS:
            v = str(v)
            if k != "description" and ("\n" in v or "\r" in v):
                raise Bad(f"the {k} is one line")
            if len(v) > LIMITS[k]:
                raise Bad(f"the {k} is at most {LIMITS[k]} characters")
            out[k] = v.strip() if k != "description" else v
        elif k == "body":
            v = sanitize_body(v)
            if len(v.encode("utf-8")) > MAX_BODY:
                raise Bad("the lab's page is at most 1 MiB")
            out[k] = v
        elif k == "scripttimeout":
            s = str(v).strip()
            if not s.isdigit() or not 0 <= int(s) <= MAX_TIMEOUT:
                raise Bad(f"the script timeout is a number of seconds from 0 to {MAX_TIMEOUT}")
            out[k] = str(int(s))
        elif k == "lock":
            if str(v) not in ("0", "1", "True", "False", "true", "false"):
                raise Bad("lock is 0 or 1")
            out[k] = "1" if str(v) in ("1", "True", "true") else "0"
        else:
            raise Bad(f"cannot change {k}")
    return out


# ---------------------------------------------------------------- reading a lab's details (from its element tree)
def meta(tree):
    """{author, description, version, body, scripttimeout, lock} as stored (None when absent)."""
    root = tree.getroot() if hasattr(tree, "getroot") else tree
    out = {k: root.get(k) for k in ("author", "version", "scripttimeout", "lock")}
    for k in ("description", "body"):
        e = root.find(k)
        out[k] = None if e is None else (e.text or "")
    return out


def public(tree):
    """The details as the app holds them in its copy of the lab (the snapshot's lab.meta, GET /lab/details): stored values
    plus the two worked out (`locked`, the script timeout in force). The body is sanitised here, on the way out, not only
    on set_meta: a lab file is hostile input (an import, a lab moved in, an API write of the body unchecked)."""
    m = meta(tree)
    if m.get("body") is not None:
        m["body"] = sanitize_body(m["body"])
    return {**m, "locked": is_locked(tree), "script_timeout": script_timeout(tree)}


def is_locked(tree):
    root = tree.getroot() if hasattr(tree, "getroot") else tree
    return str(root.get("lock") or "0") == "1"


def script_timeout(tree, default=DEFAULT_SCRIPT_TIMEOUT):
    """How long a device's config script may run at boot in this lab, in seconds (its `scripttimeout`, else 300)."""
    root = tree.getroot() if hasattr(tree, "getroot") else tree
    v = str(root.get("scripttimeout") or "").strip()
    return int(v) if v.isascii() and v.isdigit() and int(v) <= MAX_TIMEOUT else default   # "²" passes isdigit()


# ops that only run devices: allowed on a locked lab (everything that changes the lab file is refused)
RUN_ONLY = {"start", "stop", "wipe", "reload"}


def refusal(tree, op):
    """None when the op may run on this lab; the sentence when the lab is locked and the op would change it. Unlocking
    (a set_meta of `lock` alone) is always allowed."""
    if not is_locked(tree):
        return None
    kind = (op or {}).get("op")
    if kind in RUN_ONLY:
        return None
    if kind == "set_meta" and set((op.get("attrs") or {})) <= {"lock"}:
        return None
    return LOCKED

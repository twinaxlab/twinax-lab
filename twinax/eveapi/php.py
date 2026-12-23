"""The small rules of the old API's answers that scripts can see: how a value reads as a number or as text, which
dicts read as JSON lists, how a name is written with character entities. Pure functions, no I/O."""
import html.entities, json, math, re


def isset(d, k):
    return isinstance(d, dict) and d.get(k) is not None


def text(v):
    """A JSON value as the text the old API took it for."""
    if v is None or v is False:
        return ""
    if v is True:
        return "1"
    if isinstance(v, float) and math.isfinite(v) and v == int(v):    # inf / nan (JSON's 1e400, NaN) stay text (B1-09a)
        return str(int(v))
    return str(v)


def number(v):
    """The whole number a value starts with (text "12abc" is 12, "abc" is 0)."""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return int(v) if not isinstance(v, float) or math.isfinite(v) else 0    # inf / nan: no number (B1-09a)
    # 18 digits at most: int() refuses over 4,300, and one such ram in a lab file answered 500 to every call of that lab
    m = re.match(r"\s*[+-]?\d{1,18}", str(v if v is not None else ""))
    return int(m.group(0)) if m else 0


def empty(v):
    return v in (None, "", 0, "0", False) or v == [] or v == {}


def entities(s):
    """Text with &, <, >, quotes and every character that has a named entity written as that entity."""
    out = []
    for ch in text(s):
        if ch == "'":
            out.append("&#039;")
        elif ord(ch) in html.entities.codepoint2name:
            out.append(f"&{html.entities.codepoint2name[ord(ch)]};")
        else:
            out.append(ch)
    return "".join(out)


def special(s):
    """Text with &, < and > written as entities (quotes stay)."""
    return text(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def natural_key(s):
    """Order like a person reads names, without case: "lab2" before "lab10"."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p) for p in re.findall(r"\d+|\D+", str(s).lower())]   # isdigit: "²" too, int() refuses it


def listed(v):
    """An answer ready for JSON: a dict with no entries, or whose keys are 0, 1, 2... in order, reads as a list (that is
    how the old API wrote them); every other dict as an object."""
    if isinstance(v, dict):
        keys = list(v)
        if all(isinstance(k, int) and not isinstance(k, bool) or (isinstance(k, str) and re.fullmatch(r"0|[1-9]\d*", k)) for k in keys) \
                and [int(k) for k in keys] == list(range(len(keys))):
            return [listed(x) for x in v.values()]
        return {str(k): listed(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [listed(x) for x in v]
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return v


def dumps(v):
    return json.dumps(listed(v)).encode()


def shell_safe(s):
    """An image name as the old API showed it: shell characters written with a backslash before them."""
    return re.sub(r"([#&;`|*?~<>^()\[\]{}$\\\x0a\xff'\"])", r"\\\1", text(s))

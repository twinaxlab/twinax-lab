"""A lab's pictures and their clickable maps (brief L6f, inventory #39-#40). Pure: reading and writing the map, checking
a picture before it is stored. Pictures live in the lab file itself (labstore: objects.pictures, base64 + map), edited by
the lab ops add_picture / set_picture / delete_picture through l6f_ops, so every editor sees them and Undo works.

The map is kept in the `.unl` map form, so a lab moved either way keeps working: HTML <area> elements whose link names the
device with placeholders, e.g.
    <area shape='rect' coords='10,20,110,80' href='telnet://{{IP}}:{{NODE3}}'>
twinax reads the device number out of the link (a click opens that device's console in the app); a link to anything
else (a web page) is kept as it is when its scheme is a safe one. Shapes: rect (x1,y1,x2,y2), circle (x,y,r) and poly
(x1,y1,x2,y2,... at least three points), in the picture's own pixels."""
import base64
import binascii
import html
import html.parser
import re
import struct

MAX_BYTES = 8 << 20
MAX_AREAS = 500
MAX_NAME = 120
TYPES = {"image/png": "png", "image/jpeg": "jpeg", "image/gif": "gif"}
NODE_RE = re.compile(r"\{\{NODE(\d+)\}\}")
SAFE_HREF = re.compile(r"^(https?|telnet|ssh|vnc|rdp)://", re.I)
SHAPES = {"rect": 4, "circle": 3, "poly": None}


class Bad(ValueError):
    pass


# ---------------------------------------------------------------- the map
class _Areas(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found = []

    def handle_starttag(self, tag, attrs):
        if tag == "area":
            self.found.append({k.lower(): (v or "") for k, v in attrs})

    handle_startendtag = handle_starttag


def _coords(shape, text):
    nums = [x for x in re.split(r"[\s,]+", str(text or "").strip()) if x]
    try:
        vals = [int(round(float(x))) for x in nums]
    except (ValueError, OverflowError):                     # inf, 1e999: not a coordinate; that area alone is left out, never
        return None                                         # the list of the lab's pictures (Codex part 3, B27)
    need = SHAPES.get(shape)
    if need is not None and len(vals) != need:
        return None
    if shape == "poly" and (len(vals) < 6 or len(vals) % 2):
        return None
    if shape == "circle" and vals[2] <= 0:
        return None
    if any(not -100000 <= v <= 100000 for v in vals):
        return None
    if shape == "rect":                                  # corners in any order: kept as top-left, bottom-right
        x1, y1, x2, y2 = vals
        vals = [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]
    return vals


def parse_map(text):
    """The map's areas: [{"shape", "coords": [int], "node": int | None, "href": str, "title": str}]. Areas that cannot be
    drawn (an unknown shape, wrong coordinates) are left out of what is drawn; `parse_map` never raises."""
    p = _Areas()
    try:
        p.feed(str(text or ""))
        p.close()
    except Exception:
        return []
    out = []
    for a in p.found:
        shape = (a.get("shape") or "rect").lower()
        shape = {"rectangle": "rect", "circ": "circle", "polygon": "poly"}.get(shape, shape)
        if shape not in SHAPES:
            continue
        coords = _coords(shape, a.get("coords"))
        if coords is None:
            continue
        href = (a.get("href") or "").strip()
        m = NODE_RE.search(href)
        out.append({"shape": shape, "coords": coords, "node": int(m.group(1)) if m else None, "href": href,
                    "title": (a.get("title") or a.get("alt") or "").strip()[:MAX_NAME]})
    return out


def node_href(node):
    """The map link to a device's console, which twinax reads back as "open this device"."""
    return f"telnet://{{{{IP}}}}:{{{{NODE{int(node)}}}}}"


def build_map(areas):
    """The map's HTML from areas (as parse_map gives them, or as the app's editor sends them). Raises Bad with the sentence."""
    if not isinstance(areas, list):
        raise Bad("the map is a list of areas")
    if len(areas) > MAX_AREAS:
        raise Bad(f"a picture has at most {MAX_AREAS} areas")
    lines = []
    for i, a in enumerate(areas, 1):
        if not isinstance(a, dict):
            raise Bad(f"area {i} is not an area")
        shape = str(a.get("shape") or "")
        if shape not in SHAPES:
            raise Bad(f"area {i}: its shape is rect, circle or poly")
        coords = _coords(shape, ",".join(str(x) for x in a.get("coords") or []))
        if coords is None:
            raise Bad(f"area {i}: its corners do not make a {shape}")
        if a.get("node") not in (None, ""):
            try:
                href = node_href(int(a["node"]))
            except (TypeError, ValueError):
                raise Bad(f"area {i}: its device is a node number")
        else:
            href = str(a.get("href") or "").strip()
            if href and not SAFE_HREF.match(href):
                raise Bad(f"area {i}: a link opens a device, or a web, telnet, ssh, vnc or rdp address")
        title = str(a.get("title") or "").strip()[:MAX_NAME]
        attrs = f"shape='{shape}' coords='{','.join(str(c) for c in coords)}'"
        if href:
            attrs += f" href='{html.escape(href, quote=True)}'"
        if title:
            attrs += f" title='{html.escape(title, quote=True)}'"
        lines.append(f"<area {attrs}>")
    return "\n".join(lines)


def clean_map(text):
    """A map as stored by twinax: its areas written again in the safe form (anything that is not a drawable area, and any
    attribute other than shape, coords, href and title, is left out)."""
    keep = []
    for a in parse_map(text):
        if a["node"] is None and a["href"] and not SAFE_HREF.match(a["href"]):
            a = {**a, "href": ""}
        keep.append(a)
    return build_map(keep)


def nodes_named(text):
    """The device numbers a map opens."""
    return sorted({a["node"] for a in parse_map(text) if a["node"] is not None})


# ---------------------------------------------------------------- the picture itself
def image_info(data):
    """(media type, width, height) of a PNG, JPEG or GIF, read from its own header. Raises Bad for anything else."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return "image/png", w, h
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        w, h = struct.unpack("<HH", data[6:10])
        return "image/gif", w, h
    if data[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return "image/jpeg", w, h
            i += 2 + seg
        raise Bad("the JPEG picture has no size in it")
    raise Bad("a picture is a PNG, JPEG or GIF file")


def decode(b64):
    """base64 text -> bytes, checked for size. Raises Bad."""
    if not isinstance(b64, str) or not b64.strip():
        raise Bad("the picture is missing")
    if len(b64) > 4 * ((MAX_BYTES + 2) // 3) + 4096:
        raise Bad(f"a picture is at most {MAX_BYTES >> 20} MiB")
    try:
        data = base64.b64decode("".join(b64.split()), validate=True)
    except (binascii.Error, ValueError):
        raise Bad("the picture is not base64 text")
    if not data or len(data) > MAX_BYTES:
        raise Bad(f"a picture is at most {MAX_BYTES >> 20} MiB")
    return data


def check_name(name, default="picture"):
    n = str(name if name is not None else default).strip()
    if not n or len(n) > MAX_NAME or any(ord(c) < 32 for c in n):
        raise Bad(f"a picture's name is 1 to {MAX_NAME} characters on one line")
    return n


def check_op(op):
    """An add_picture / set_picture op made safe before it is applied: the image's real type and size read from its
    bytes (never what the sender claims), the name checked, the map written in its safe form. Raises Bad."""
    out = dict(op)
    if "areas" in out:                                   # the editor sends areas; the lab stores the map HTML
        out["map"] = build_map(out.pop("areas"))
    elif out.get("map") is not None:
        out["map"] = clean_map(out["map"])
    if out.get("op") == "add_picture" or "data" in out:
        data = decode(out.get("data"))
        out["type"], out["width"], out["height"] = image_info(data)
        out["data"] = base64.b64encode(data).decode("ascii")
    if out.get("op") == "add_picture" or "name" in out:
        out["name"] = check_name(out.get("name"))
    return out


def listing(pictures):
    """labstore.Lab.pictures() -> what the app lists: no image bytes (they come one by one), the areas read out."""
    out = []
    for pid, p in sorted(pictures.items(), key=lambda kv: int(kv[0]) if str(kv[0]).lstrip("-").isdigit() else 0):
        raw = p.get("data") or ""
        out.append({"id": p.get("id"), "name": p.get("name") or f"picture {pid}", "type": p.get("type") or "image/png",
                    "width": p.get("width"), "height": p.get("height"), "bytes": len(raw) * 3 // 4, "areas": parse_map(p.get("map")),
                    "map": p.get("map") or ""})
    return out

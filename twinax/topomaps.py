"""Per-lab logical topology images and device areas."""
import base64, binascii, contextlib, json, math, os, re, tempfile, threading, uuid

import core

ROOT = os.path.join(core.DATA, "topomaps")
LIMIT = 8 * 1024 * 1024
lock = threading.RLock()


def directory(c):
    lab_id = core.lab_uuid(core.need_lab(c.user), c.cookie)
    try:
        if str(uuid.UUID(lab_id)) != lab_id.lower():
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise core.Fail(400, "invalid lab id")
    root = os.path.realpath(ROOT)
    path = os.path.join(root, lab_id.lower())
    if os.path.islink(path) or os.path.realpath(path) != path:
        raise core.Fail(400, "unsafe lab directory")
    return path


def safe_file(path, name):
    target = os.path.join(path, name)
    if os.path.islink(target) or os.path.realpath(target) != target:
        raise core.Fail(400, "unsafe map file")
    return target


def read_maps(path):
    try:
        with open(safe_file(path, "maps.json"), encoding="utf-8") as f:
            contents = f.read()
    except FileNotFoundError:
        return []
    except UnicodeDecodeError:
        raise core.Fail(500, "invalid maps metadata")
    try:
        data = json.loads(contents)
    except json.JSONDecodeError:
        raise core.Fail(500, "invalid maps metadata")
    if not isinstance(data, list):
        raise core.Fail(500, "invalid maps metadata")
    return data


def write_maps(path, maps):
    os.makedirs(path, exist_ok=True)
    target = safe_file(path, "maps.json")
    fd, temp = tempfile.mkstemp(prefix=".maps-", dir=path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(maps, f, ensure_ascii=False)
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def editor(c):
    if c.user.get("role") not in ("admin", "editor"):
        raise core.Fail(403, "your role can run labs but not change them")
    if not isinstance(c.body, dict):
        raise core.Fail(400, "request body must be an object")


def name_of(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120:
        raise core.Fail(400, "name must be 1 to 120 characters")
    return value.strip()


def map_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise core.Fail(400, "invalid map id")
    return value


def find(maps, value):
    value = map_id(value)
    for item in maps:
        if item.get("id") == value:
            return item
    raise core.Fail(404, "map not found")


def image_path(path, item):
    value = map_id(item.get("id"))
    name = item.get("image")
    if name not in (value + ".png", value + ".jpg"):
        raise core.Fail(400, "invalid image file")
    return safe_file(path, name)


def list_maps(c):
    with lock:
        return read_maps(directory(c))


def create(c):
    editor(c)
    return add(directory(c), c.body.get("name"), c.body.get("image"))


def add(path, name, encoded, areas=(), links=()):
    """One more picture of the lab whose folder is `path`, checked as an edit of it is -> its entry."""
    name, areas, links = name_of(name), validate_areas(list(areas)), validate_links(list(links))
    if not isinstance(encoded, str) or len(encoded) > 4 * ((LIMIT + 2) // 3):
        raise core.Fail(400, "image must be base64 and at most 8 MiB")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise core.Fail(400, "invalid base64 image")
    if not data or len(data) > LIMIT:
        raise core.Fail(400, "image must be at most 8 MiB")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = ".png"
    elif data.startswith(b"\xff\xd8\xff"):
        ext = ".jpg"
    else:
        raise core.Fail(400, "image must be PNG or JPEG")
    item = {"id": uuid.uuid4().hex, "name": name, "image": "", "areas": areas, "links": links}
    item["image"] = item["id"] + ext
    with lock:
        maps = read_maps(path)
        os.makedirs(path, exist_ok=True)
        target = image_path(path, item)
        try:
            with open(target, "xb") as f:
                f.write(data)
            write_maps(path, maps + [item])
        except Exception:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(target)
            raise
    return item


def _num(v):
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v) and 0 <= v <= 100


def _id(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 < v <= 2147483647


def validate_areas(areas):
    """Device areas: a rectangle or ellipse in % of the picture, linked to a lab node, with an optional short label."""
    if not isinstance(areas, list) or len(areas) > 1000:
        raise core.Fail(400, "areas must be a list of at most 1000 shapes")
    result = []
    for area in areas:
        if not isinstance(area, dict):
            raise core.Fail(400, "invalid area")
        values = [area.get(k) for k in ("x", "y", "w", "h")]
        if not all(_num(v) for v in values) or not _id(area.get("node")):
            raise core.Fail(400, "invalid area or device")
        x, y, w, h = values
        if w <= 0 or h <= 0 or x + w > 100.001 or y + h > 100.001:
            raise core.Fail(400, "an area must fit inside the picture")
        shape = area.get("shape", "rect")
        if shape not in ("rect", "ellipse"):
            raise core.Fail(400, "shape must be rect or ellipse")
        label = area.get("label") or ""
        if not isinstance(label, str) or len(label) > 40:
            raise core.Fail(400, "a label is at most 40 characters")
        result.append({"x": x, "y": y, "w": w, "h": h, "node": area["node"], "shape": shape, "label": label.strip()})
    return result


def validate_links(links):
    """Cables drawn on the picture: a polyline (2 to 30 points, % of the picture) linked to a lab network."""
    if links is None:
        return []
    if not isinstance(links, list) or len(links) > 500:
        raise core.Fail(400, "links must be a list of at most 500 lines")
    result = []
    for link in links:
        pts = link.get("points") if isinstance(link, dict) else None
        if (not isinstance(pts, list) or not 2 <= len(pts) <= 30 or not _id(link.get("net"))
                or not all(isinstance(q, list) and len(q) == 2 and all(_num(v) for v in q) for q in pts)):
            raise core.Fail(400, "invalid link line or network")
        result.append({"points": [[float(a), float(b)] for a, b in pts], "net": link["net"]})
    return result


def save(c):
    editor(c)
    path = directory(c)
    name = name_of(c.body.get("name"))
    areas = validate_areas(c.body.get("areas"))
    links = validate_links(c.body.get("links"))
    with lock:
        maps = read_maps(path)
        item = find(maps, c.body.get("id"))
        item.update(name=name, areas=areas, links=links)
        write_maps(path, maps)
        return item


def delete(c):
    editor(c)
    path = directory(c)
    with lock:
        maps = read_maps(path)
        item = find(maps, c.body.get("id"))
        target = image_path(path, item)
        if os.path.exists(target) and not os.path.isfile(target):
            raise core.Fail(400, "invalid image file")
        write_maps(path, [m for m in maps if m["id"] != item["id"]])
        try:
            os.unlink(target)
        except FileNotFoundError:
            pass
    return {"deleted": item["id"]}


def image(c):
    path = directory(c)
    with lock:
        item = find(read_maps(path), c.q.get("id"))
        target = image_path(path, item)
        try:
            with open(target, "rb") as f:
                data = f.read(LIMIT + 1)
        except FileNotFoundError:
            raise core.Fail(404, "image not found")
        if len(data) > LIMIT:
            raise core.Fail(400, "image exceeds 8 MiB")
    c.handler.reply(200, raw=data, ctype="image/png" if item["image"].endswith(".png") else "image/jpeg",
                    extra={"X-Content-Type-Options": "nosniff"})
    return core.SENT


core.EXTRA_ROUTES.update({
    ("GET", "/topomaps"): list_maps,
    ("POST", "/topomaps"): create,
    ("POST", "/topomaps/save"): save,
    ("POST", "/topomaps/delete"): delete,
    ("GET", "/topomaps/image"): image,
})

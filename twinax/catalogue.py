"""Open labs catalogue. catalogue/labs.json holds metadata and source links only, never the labs themselves; a lab
is downloaded from its source when the user clicks Get, then handed to the normal lab import.

Only entries whose licence allows redistribution are listed (decision D8: every Example lab installs with one click);
downloadable() still refuses GPL or link-only entries should one be added.
"""
import hashlib, json, os, re, threading, time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
import urllib.error, urllib.parse, urllib.request

import core
import labstore
from core import Fail, EXTRA_ROUTES

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalogue", "labs.json")
MAX_BYTES = 50 << 20
TIMEOUT = 60
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,120}")
CACHE_DIR = None                                       # tests point this at a temp folder
RECHECK = 7 * 86400
TOPICS = {"CCNA", "CCNP", "OSPF", "BGP", "STP", "VLAN", "ACL", "security", "switching", "routing",
          "networking", "MPLS", "firewall", "troubleshooting", "design", "automation", "DHCP", "static routing",
          "EIGRP", "GRE", "VPN", "addressing", "IPv4", "IPv6", "inter-VLAN", "campus", "data centre", "SOHO",
          "CDP", "LLDP", "EtherChannel", "VTP", "PCC", "load balancing", "PBR", "redistribution"}
TOPIC_MAP = {"CE-REDES": "networking", "CE-SEGURIDAD": "security", "ROUTE": "routing"}


def load(path=None):
    with open(path or FILE, encoding="utf-8") as f:
        return json.load(f)


def downloadable(e):
    """GPL (and anything flagged link_only) is never fetched by twinax."""
    return bool(e.get("url")) and not e.get("link_only") and "GPL" not in str(e.get("licence", "")).upper()


def check_url(url, hosts):
    u = urllib.parse.urlsplit(str(url))
    if u.scheme != "https":
        raise Fail(400, "only https downloads are allowed")
    if (u.hostname or "").lower() not in {h.lower() for h in hosts}:
        raise Fail(400, f"{u.hostname} is not an allowed download host")
    return url


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl, self.hosts)                  # each hop must stay https and on the list
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, hosts, cap=MAX_BYTES, timeout=TIMEOUT, opener=None, since=None, meta=None):
    """Fetch `url` (https, listed host, redirects checked) into memory. Plain-word errors.
    `since` = {"etag", "last_modified"} makes the request conditional (a 304 raises Fail 304); `meta` receives the
    answer's ETag / Last-Modified."""
    check_url(url, hosts)
    op = opener or urllib.request.build_opener(_Redirects(hosts))
    deadline = time.monotonic() + timeout
    hdr = {"User-Agent": "twinax-catalogue"}
    if since and since.get("etag"):
        hdr["If-None-Match"] = since["etag"]
    if since and since.get("last_modified"):
        hdr["If-Modified-Since"] = since["last_modified"]
    try:
        with op.open(urllib.request.Request(url, headers=hdr), timeout=min(timeout, 20)) as r:
            if meta is not None:
                meta["etag"], meta["last_modified"] = r.headers.get("ETag"), r.headers.get("Last-Modified")
            if int(r.headers.get("Content-Length") or 0) > cap:
                raise Fail(413, "the lab is larger than 50 MB")
            out = bytearray()
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    return bytes(out)
                out += chunk
                if len(out) > cap:
                    raise Fail(413, "the lab is larger than 50 MB")
                if time.monotonic() > deadline:
                    raise Fail(504, "the download took longer than 60 seconds")
    except Fail:
        raise
    except urllib.error.HTTPError as e:
        if e.code == 304:
            raise Fail(304, "not modified")
        raise Fail(502, f"the source answered {e.code}; the lab may have moved")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Fail(502, f"could not download the lab: {getattr(e, 'reason', e)}")


def find(cat, lab_id):
    for e in cat.get("labs", []):
        if e.get("id") == lab_id:
            return e
    raise Fail(404, "no such lab in the catalogue")


def with_credit(data, credit):
    if not credit:
        return data
    try:
        lab = labstore.parse(data)
    except labstore.LabFormatError:
        raise Fail(400, "the downloaded file is not a lab file")
    root = lab.tree.getroot()
    desc = root.find("description")
    if desc is None:
        desc = ET.Element("description")
        root.insert(0, desc)
    text = desc.text or ""
    new = [l for l in credit.split("\n") if l and l not in text]      # each line once: a re-import adds nothing twice
    if new:
        desc.text = text + ("\n\n" if text else "") + "\n".join(new)
    return lab.to_yaml().encode()                # whole, with what an exported file carries beside the lab


def source_text(e):
    """What an imported lab keeps of where it came from (audit CB-24): its credit, source, revision and licence, written into
    the lab's description, so it stays with the lab file, its copies and its export."""
    lines = [e.get("credit") or ""]
    if e.get("repo") or e.get("url"):
        rev = f" at commit {e['commit']}" if e.get("commit") else ""
        lines.append(f"Source: {e.get('repo') or e.get('url')}{rev}" + (f", file sha256 {e['sha256']}" if e.get("sha256") else ""))
    if e.get("licence"):
        lic = e["licence"] + (f" ({e['licence_url']})" if e.get("licence_url") else "")
        lines.append(f"Licence: {lic}" + (f"; {e['copyright']}" if e.get("copyright") else ""))
    return "\n".join(l for l in lines if l)


def get_lab(cat, lab_id, folder, fetch=download, importer=None):
    """Download one catalogue lab and import it into `folder`; returns the imported lab paths. A lab whose file is not the
    one checked when it was listed (its sha256 in labs.json, audit R-7) is refused: the source changed it since."""
    e = find(cat, lab_id)
    if not downloadable(e):
        raise Fail(403, f"{e.get('licence', 'this licence')} labs cannot be downloaded by twinax lab")
    data = fetch(e["url"], cat.get("hosts", []))
    if e.get("sha256") and hashlib.sha256(data).hexdigest() != e["sha256"]:
        raise Fail(409, "the lab at its source is not the one twinax lab checked; it was not added")
    text = source_text(e)
    if importer is None:
        import labs, store
        importer = lambda d: [labs.add_lab(labs.abs_path(folder), n, with_credit(x, text)) for n, x in store.extract_labs(d)]
    try:
        made = importer(data)
    except Fail:
        raise
    except Exception:
        raise Fail(400, "the downloaded file is not a lab that can be imported")
    if not made:
        raise Fail(400, "the download holds no lab file")
    return made


# ------------------------------------------------------------------ previews (topology drawn from the real lab)
def cache_dir():
    if CACHE_DIR:
        return CACHE_DIR
    return os.path.join(getattr(core, "DATA", "/var/lib/twinax/data"), "catalogue-cache")


def cache_file(lab_id):
    if not _ID.fullmatch(str(lab_id)):
        raise Fail(400, "id is missing or invalid")
    return os.path.join(cache_dir(), lab_id + ".json")


def read_cache(lab_id):
    try:
        with open(cache_file(lab_id), encoding="utf-8") as f:
            c = json.load(f)
        return c if isinstance(c, dict) and isinstance(c.get("thumb"), dict) else None
    except (OSError, ValueError, Fail):
        return None


def write_cache(lab_id, c):
    """Only the picture data goes to disk, never the lab file."""
    os.makedirs(cache_dir(), exist_ok=True)
    f = cache_file(lab_id)
    with open(f + ".tmp", "w", encoding="utf-8") as h:
        json.dump(c, h)
    os.replace(f + ".tmp", f)


def build_preview(data, extract=None, thumber=None):
    """thumb / nodes / images from downloaded bytes (a lab file or an archive holding one)."""
    if extract is None or thumber is None:
        import labs, store
        extract, thumber = extract or store.extract_labs, thumber or labs.preview
    found = extract(data)
    if not found:
        raise Fail(400, "the download holds no lab file")
    p = thumber(found[0][1])
    types = {}
    for node in labstore.parse(found[0][1]).tree.iter("node"):
        kind, image = node.get("type"), node.get("image")
        if kind in ("qemu", "iol", "dynamips", "docker") and image:
            types.setdefault(image, set()).add(kind)
    p["image_types"] = {image: sorted(kinds) for image, kinds in types.items()}
    return p


def refresh(cat, e, fetch=download, extract=None, thumber=None, now=None):
    """Make sure entry `e` has a fresh cached preview. True when it fetched or re-checked; failures leave the cache alone."""
    now = time.time() if now is None else now
    old = read_cache(e["id"])
    if old and "image_types" in old and now - old.get("checked", 0) < RECHECK:
        return False
    meta = {}
    try:
        try:
            kw = {"since": old, "meta": meta} if old and "image_types" in old else {"meta": meta}
            data = fetch(e["url"], cat.get("hosts", []), **kw)
        except Fail as f:
            if f.code == 304 and old:
                write_cache(e["id"], dict(old, checked=now))
                return True
            raise
        p = build_preview(data, extract, thumber)
        write_cache(e["id"], {"checked": now, "etag": meta.get("etag"), "last_modified": meta.get("last_modified"),
                              "thumb": p["thumb"], "nodes": p["nodes"], "images": p["images"], "image_types": p["image_types"]})
        return True
    except Exception as ex:
        print(f"catalogue preview for {e.get('id')} skipped: {getattr(ex, 'msg', ex)}", flush=True)
        return False


def warm(cat=None, workers=2, **kw):
    """Fill the preview cache. GPL entries are read too (a public file, only to draw a picture); they are still
    never offered for download."""
    cat = cat or load()
    todo = [e for e in cat.get("labs", []) if e.get("url") and _ID.fullmatch(str(e.get("id", "")))]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(lambda e: refresh(cat, e, **kw), todo))


def r_list(c):
    cat = load()
    labs = []
    for e in cat.get("labs", []):
        v = dict(e)
        v["tags"] = list(dict.fromkeys(t for tag in e.get("tags", []) if (t := TOPIC_MAP.get(tag, tag)) in TOPICS))
        v["words"] = e.get("tags", [])                 # its own tags, a vendor's name among them: for the search only
        p = read_cache(e.get("id", "")) if e.get("id") else None
        if p:
            v["thumb"], v["nodes"], v["images"] = p["thumb"], p.get("nodes", 0), p.get("images") or v.get("images", [])
            v["image_types"] = p.get("image_types", {})
        v["downloadable"] = downloadable(e)
        v.pop("url", None)                             # the server owns the URL; the browser only sends the id
        labs.append(v)
    return {"labs": labs}


def image_status(rows, index, store):
    out = {}
    for r in rows:
        status = "installed" if r["installed"] else "missing"
        out.setdefault(r["type"], {})[r["image"]] = {"status": status, "name": store.product_of(r["image"], r["type"])[1]["product"]}
    return out


def r_images(c):
    import store
    pairs = {(kind, image) for lab in r_list(c)["labs"] for image, kinds in lab.get("image_types", {}).items()
             for kind in kinds if kind in ("qemu", "iol", "dynamips", "docker")}
    nodes = {str(i): {"type": kind, "image": image} for i, (kind, image) in enumerate(pairs)}
    rows = store.lab_images(nodes, core.ADDONS, store.docker_present() if any(kind == "docker" for kind, _ in pairs) else set())
    return {"images": image_status(rows, None, store)}


def r_get(c):
    import live
    live.can_edit(dict(c.user, lab_level=None))   # the role's rule: a lab is fetched into a folder, not into the open lab
    b = c.body
    lab_id = str(b.get("id") or "")
    if not _ID.fullmatch(lab_id):
        raise Fail(400, "id is missing or invalid")
    folder = str(b.get("folder") or "/")
    import labs
    if not os.path.isdir(labs.abs_path(folder)):
        raise Fail(404, "no such folder")
    return {"imported": get_lab(load(), lab_id, folder)}


EXTRA_ROUTES[("GET", "/catalogue/labs")] = r_list
EXTRA_ROUTES[("GET", "/catalogue/images")] = r_images
EXTRA_ROUTES[("POST", "/catalogue/labs/get")] = r_get


if hasattr(core, "timer_loop"):                        # real service only, not the unit tests' stand-in core
    threading.Thread(target=warm, daemon=True).start()

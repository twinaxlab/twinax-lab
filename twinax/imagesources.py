"""Image sources: lists of images this server can offer on the Images page (release order G, step 4; design
docs/superpowers/specs/2026-12-24-image-store-design.md).

A source is one http(s) address of
  - a twinax list: {"format": "twinax-images/1", "images": [{"template", "version", "type", "files": [{"file", "md5",
    "size", "url"?, "compression"?, "dest"?}], "vendor_url"?}]} (one file may be given flat: file, md5, size, url);
  - an appliance file (.gns3a, JSON): a device's settings and its images (file name, version, md5, size, direct link or
    the vendor's page);
  - an archive (.zip, .tar.gz) holding such files: a repository of them (a https://github.com/<owner>/<repo> address is
    read as its archive).
twinax's own list (catalogue/images.json) is always the first source. Each read is kept (<DATA>/image-sources/), read again
on Refresh or once a day; a source that cannot be read keeps its last good list, with the reason.

An entry is got in one of three ways: "docker" (the image store's own pull), "direct" (every file has a link: a job,
`imagesources.py fetch <spec>`, downloads them into an upload of the store and finishes it as an upload is finished, so
conversion, checks and the all-or-nothing placement are the upload's own), "vendor" (nothing is fetched: the answer
names the vendor's page and the files the upload must match). stdlib only."""
import bz2, contextlib, errno, gzip, hashlib, http.client, io, json, lzma, os, re, socket, sys, tarfile, threading, time, types, urllib.parse, urllib.request, zipfile

import core
from core import Fail, EXTRA_ROUTES

HERE = os.path.dirname(os.path.abspath(__file__))
BUILT_IN = os.path.join(HERE, "catalogue", "images.json")
OWN = "twinax"                                   # the built-in list's id
LIST_MAX, ARCHIVE_MAX, MEMBER_MAX, MEMBERS_MAX = 8 << 20, 32 << 20, 1 << 20, 5000
FRESH = 86400                                    # a source read longer ago than this is read again (in the background)
TIMEOUT = 30
KINDS = {"qemu": "qemu", "docker": "docker", "iou": "iol", "dynamips": "dynamips"}
PACKED = ("zip", "gzip", "bzip2", "xz")          # what a file may be packed in; 7z is refused (no reader in the stdlib)
X86 = (None, "", "x86_64", "i386", "x86")        # owner 12-05: Intel/AMD only
TEMPLATE = re.compile(r"[a-z][a-z0-9]{1,30}")    # store.TPL_NAME
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,120}")   # store.UPLOAD_NAME
MD5 = re.compile(r"[0-9a-f]{32}")
DISK = {"hda_disk_image": "hda", "hdb_disk_image": "hdb", "hdc_disk_image": "hdc", "hdd_disk_image": "hdd"}
VIRTIO = {"hda": "virtioa", "hdb": "virtiob", "hdc": "virtioc", "hdd": "virtiod"}
OPTIONS = {"telnet": "-machine type=pc,accel=kvm -serial mon:stdio -nographic -no-user-config -nodefaults -rtc base=utc",
           "vnc": "-machine type=pc,accel=kvm -vga std -usbdevice tablet -boot order=cd"}
_lock = threading.Lock()
_list_lock = threading.Lock()                    # the admin's list: read, changed and written as one step
_reading = set()


class SourceError(Exception):
    """Said to the user in one sentence."""


# ---------------------------------------------------------------- reading a source
def _data():
    return core.DATA


def _why(e):
    """A network error in words a person can act on (Duet C-308)."""
    r = getattr(e, "reason", None) or e
    t = str(r).lower()
    if isinstance(r, socket.gaierror):
        return "its host name cannot be found (check the address and this server's internet connection)"
    if isinstance(r, TimeoutError) or "timed out" in t:
        return "it did not answer in time"
    if isinstance(r, ConnectionRefusedError):
        return "nothing answers at that address"
    if isinstance(r, OSError) and r.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH):
        return "this server has no way to reach it"
    return str(r)


def _fetch(url, limit, opener=None):
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise SourceError("a source is an http or https address")
    gh = re.fullmatch(r"https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?", url)
    if gh:                                       # a repository's page: its archive holds the files
        url = f"https://github.com/{gh[1]}/{gh[2]}/archive/HEAD.zip"
    req = urllib.request.Request(url, headers={"User-Agent": "twinax-lab"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=TIMEOUT) as r:
            data = r.read(limit + 1)
    except (OSError, ValueError, http.client.HTTPException) as e:      # IncompleteRead: a cut download is no OSError
        raise SourceError(f"it could not be read: {_why(e)}")
    if len(data) > limit:
        raise SourceError(f"it is larger than {limit >> 20} MB")
    return data


def parse(data):
    """The bytes of a source -> (entries, problems): every image it offers, normalised; a file inside it that cannot be read
    is one problem, never the end of the others."""
    if data[:4] == b"PK\x03\x04":
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise SourceError("its archive is damaged")
        # read at most a member's cap: a size the archive states is not trusted
        members = [(i.filename, i.file_size, lambda i=i: z.open(i).read(MEMBER_MAX + 1)) for i in z.infolist() if not i.is_dir()]
    elif data[:2] == b"\x1f\x8b":
        try:
            t = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
            members = [(m.name, m.size, lambda m=m: t.extractfile(m).read(MEMBER_MAX + 1)) for m in t.getmembers() if m.isfile()]
        except Exception:                        # TarError, EOFError, zlib.error: a cut or damaged archive
            raise SourceError("its archive is damaged")
    else:
        if len(data) > LIST_MAX:
            raise SourceError(f"a list is at most {LIST_MAX >> 20} MB")
        return _parse_doc(_json(data)), []
    out, problems, n = [], [], 0
    for name, size, read in members:
        if not name.lower().endswith((".gns3a", ".json")):
            continue
        n += 1
        if n > MEMBERS_MAX:
            problems.append(f"only the first {MEMBERS_MAX} files were read")
            break
        try:
            data = read() if size <= MEMBER_MAX else b""
            if not data or len(data) > MEMBER_MAX:
                raise SourceError("larger than 1 MB")
            out += _parse_doc(_json(data))
        except SourceError as e:
            if name.lower().endswith(".gns3a"):     # another JSON file of the repository is no list: not a problem
                problems.append(f"{os.path.basename(name)}: {e}")
        except Exception as e:                   # a damaged member (bad CRC, encrypted, cut, unknown packing): that file only
            problems.append(f"{os.path.basename(name)}: it could not be unpacked ({type(e).__name__})")
    if not n:
        raise SourceError("its archive holds no list or appliance file")
    return out, problems


def _json(data):
    try:
        return json.loads(data)
    except (ValueError, UnicodeDecodeError):
        raise SourceError("it is not a list of images twinax reads")


def _parse_doc(d):
    try:
        if isinstance(d, dict) and str(d.get("format", "")).startswith("twinax-images/"):
            return [e for e in (_own(x) for x in d.get("images") or []) if e]
        if isinstance(d, dict) and "registry_version" in d:
            return appliance_entries(d)
    except (TypeError, AttributeError, KeyError, ValueError) as e:      # a value of another shape than the format's
        raise SourceError(f"it is not a list of images twinax reads ({type(e).__name__})")
    raise SourceError("it is not a list of images twinax reads")


def _meta(product, vendor, page):
    """The words shown beside an entry: text only, and a vendor page only as an http(s) address (it becomes a link)."""
    page = page if isinstance(page, str) and page.startswith(("http://", "https://")) else None
    return {"product": str(product)[:120] if product else None, "vendor": str(vendor)[:60] if vendor else None, "vendor_url": page}


def _file(f, compression=None):
    """One file of an entry, checked: its name, size and md5 are what an upload of it must match."""
    if not isinstance(f, dict):
        return None
    name, md5, size = os.path.basename(str(f.get("file") or f.get("filename") or "")), str(f.get("md5") or f.get("md5sum") or "").lower(), f.get("size", f.get("filesize"))
    if not VERSION.fullmatch(name) or not MD5.fullmatch(md5) or isinstance(size, bool) or not isinstance(size, int) or size < 1:
        return None
    url = f.get("url") or f.get("direct_download_url") or None
    packed = f.get("compression", compression) or None
    return {"file": name, "md5": md5, "size": size, "url": url if isinstance(url, str) and url.startswith(("http://", "https://")) else None,
            "compression": packed, **({"dest": f["dest"]} if isinstance(f.get("dest"), str) else {})}


def _how(kind, files):
    if kind == "docker":
        return "docker"
    return "direct" if files and all(f["url"] and (f["compression"] in (None, *PACKED)) for f in files) else "vendor"


def _own(x):
    """One entry of a twinax list."""
    if not isinstance(x, dict):
        return None
    kind, tpl, ver = x.get("type"), str(x.get("template") or ""), str(x.get("version") or "")
    if kind not in KINDS.values() or not TEMPLATE.fullmatch(tpl) or not VERSION.fullmatch(ver):
        return None
    if kind == "docker":
        image = _tagged(str(x.get("image") or ""))
        return {"template": tpl, "version": ver, "type": kind, "image": image, "files": [], "how": "docker",
                **_meta(x.get("product"), x.get("vendor"), x.get("vendor_url"))} if image else None
    files = [_file(f) for f in (x.get("files") or [x])]
    if not files or None in files:
        return None
    return {"template": tpl, "version": ver, "type": kind, "files": files, "how": _how(kind, files),
            **_meta(x.get("product"), x.get("vendor"), x.get("vendor_url"))}


def _tagged(image):
    """A container image named as `docker images` names it once pulled: no tag is :latest."""
    return image + ":latest" if image and ":" not in image.rsplit("/", 1)[-1] else image


def slug(name):
    s = re.sub(r"[^a-z0-9]", "", str(name).lower())[:30]
    return s if s[:1].isalpha() and len(s) > 1 else ("dev" + s)[:30]


def _settings(d):
    """{settings name: (kind, properties)} and the default one's name, for both generations of the format."""
    if isinstance(d.get("settings"), list):
        named = {s.get("name"): s for s in d["settings"] if isinstance(s, dict)}
        first = next((s for s in d["settings"] if isinstance(s, dict) and s.get("default")), None) or next(iter(named.values()), None)
        if not first:
            return {}, None
        base = first.get("template_properties") or {}
        return {n: (s.get("template_type") or first.get("template_type"), {**base, **(s.get("template_properties") or {})})
                for n, s in named.items()}, first.get("name")
    for k in KINDS:
        if isinstance(d.get(k), dict):
            props = dict(d[k])
            for top in ("port_name_format", "first_port_name"):
                if d.get(top) is not None:
                    props[top] = d[top]
            return {"": (k, props)}, ""
    return {}, None


def appliance_template(d, kind, props):
    """An appliance's settings as twinax's template shape (store.check_template reads it)."""
    name = re.sub(r"\s+", " ", str(d.get("name") or "Device"))[:60]
    t = {"type": kind, "name": name, "description": name}     # the device list names a type by its description
    if kind != "qemu":
        return t
    console = str(props.get("console_type") or "telnet")
    console = "spice" if console.startswith("spice") else console if console in ("telnet", "vnc") else "telnet"
    t.update(cpu=_int(props.get("cpus"), 1), ram=_int(props.get("ram"), 512), ethernet=_int(props.get("adapters"), 1),
             console=console, qemu_arch="x86_64",
             qemu_options=(OPTIONS["telnet" if console == "telnet" else "vnc"] + " " + str(props.get("options") or "")).strip())
    if props.get("adapter_type"):
        t["qemu_nic"] = str(props["adapter_type"])
    fmt = str(props.get("port_name_format") or "")
    # its numbers: {0} or {port0} from 0, {port1} from 1; a segment number has no twinax form: the default names then
    fmt = fmt.replace("{port0}", "{0}").replace("{port1}", "{1}")
    if fmt and re.fullmatch(r"[^{}]*\{[01]\}[^{}]*", fmt):
        t["eth_format"] = fmt
        if props.get("first_port_name"):
            start = 1 if "{1}" in fmt else 0
            t["eth_name"] = [str(props["first_port_name"])] + [fmt.replace("{0}", str(i)).replace("{1}", str(i))
                                                               for i in range(start, start + t["ethernet"] - 1)]
    return t


def _int(v, default):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return default
    return v if v >= 1 else default


def appliance_entries(d):
    """An appliance file -> one entry per version this machine can run, each with the device type its settings make."""
    sets, default = _settings(d)
    if default is None:
        raise SourceError("it names no device settings")
    tpl = slug(d.get("name") or d.get("product_name") or "")
    meta = _meta(d.get("name"), d.get("vendor_name"), d.get("vendor_url"))
    k, props = sets.get(default) or (None, {})
    if k == "docker":
        image = _tagged(str(props.get("image") or ""))
        if not image:
            raise SourceError("its container has no image")
        tag = image.rsplit(":", 1)[1]
        return [{"template": tpl, "version": tag, "type": "docker", "image": image, "files": [], "how": "docker", **meta,
                 "settings": appliance_template(d, "docker", props)}]
    images = {i.get("filename"): i for i in d.get("images") or [] if isinstance(i, dict)}
    out = []
    for v in d.get("versions") or []:
        if not isinstance(v, dict) or not isinstance(v.get("images"), dict):
            continue
        k, props = sets.get(v.get("settings") or default) or sets.get(default) or (None, {})
        kind = KINDS.get(k)
        if not kind or (props.get("platform") or props.get("arch")) not in X86:
            continue
        files, ok = [], True
        for role, fname in v["images"].items():
            f = _file(images.get(fname))
            if not f:
                ok = False
                break
            if kind == "qemu":
                if role == "cdrom_image":
                    f["dest"] = "cdrom.iso"
                elif role in DISK:
                    disk = DISK[role]
                    virtio = str(props.get(f"{disk}_disk_interface") or "") == "virtio"
                    f["dest"] = (VIRTIO[disk] if virtio else disk) + ".qcow2"
                else:                            # a kernel, an initrd, a BIOS: twinax's builder takes disks only
                    ok = False
                    break
            files.append(f)
        version = re.sub(r"[^A-Za-z0-9._+-]+", "-", re.sub(r"\s*\((x86_64|amd64|x86|i386)\)\s*$", "", str(v.get("name") or ""))).strip("-.")
        if not ok or not files or not VERSION.fullmatch(version or "-") or kind in ("iol", "dynamips") and len(files) != 1:
            continue
        out.append({"template": tpl, "version": version, "type": kind, "files": files, "how": _how(kind, files), **meta,
                    "settings": appliance_template(d, kind, props)})
    return out


# ---------------------------------------------------------------- the sources and what they offer
def _list_path():
    return os.path.join(_data(), "image-sources.json")


def _cache_path(sid):
    return os.path.join(_data(), "image-sources", sid + ".json")


def sid(url):
    return hashlib.sha1(url.encode()).hexdigest()[:12]


def configured():
    try:
        with open(_list_path(), encoding="utf-8") as f:
            d = json.load(f)
        return [s for s in d.get("sources") or [] if isinstance(s, dict) and isinstance(s.get("url"), str)]
    except (OSError, ValueError, AttributeError):
        return []


def _save_list(rows):
    import durable
    os.makedirs(_data(), exist_ok=True)
    durable.write(_list_path(), json.dumps({"sources": rows}, indent=1))


_seen = {}                                       # cache file -> (its mtime_ns and size, what it holds)


def _cached(s):
    p = _cache_path(s)
    try:
        st = os.stat(p)
        key = (st.st_mtime_ns, st.st_size)
        if _seen.get(p, (None,))[0] != key:
            with open(p, encoding="utf-8") as f:
                doc = json.load(f)
            ok = isinstance(doc, dict) and all(isinstance(doc.get(k) or 0, (int, float)) for k in ("at", "tried")) \
                and isinstance(doc.get("problems") or [], list)
            _seen[p] = (key, doc if ok else None)            # a damaged one is as good as none: read again
        return _seen[p][1]
    except (OSError, ValueError, RecursionError):
        return None


def read(url, opener=None):
    """Read one source now and keep what it gave (or, failing, keep the last good list with the reason)."""
    s = sid(url)
    old = _cached(s) or {}
    try:
        entries, problems = parse(_fetch(url, ARCHIVE_MAX, opener))
        doc = {"url": url, "at": int(time.time()), "entries": entries, "problems": problems[:20], "error": None}
    except Exception as e:                       # whatever went wrong: the last good list stays, with the reason and the time
        doc = {**old, "url": url, "error": str(e) if isinstance(e, SourceError) else f"it could not be read ({type(e).__name__})",
               "tried": int(time.time())}
        doc.setdefault("entries", [])
    import durable
    os.makedirs(os.path.dirname(_cache_path(s)), exist_ok=True)
    durable.write(_cache_path(s), json.dumps(doc))
    return doc


def _read_later(url):
    with _lock:
        if url in _reading:
            return
        _reading.add(url)

    def run():
        try:
            read(url)
            with _list_lock:                     # removed while it was read: its kept list goes too
                if not any(r["url"] == url for r in configured()):
                    with contextlib.suppress(OSError):
                        os.remove(_cache_path(sid(url)))
        finally:
            with _lock:
                _reading.discard(url)
    threading.Thread(target=run, daemon=True, name="image-source").start()


def _own_list():
    try:
        with open(BUILT_IN, encoding="utf-8") as f:
            return _parse_doc(json.load(f))
    except (OSError, ValueError, SourceError):
        return []


def all_entries():
    """[(source id, entry)] of every source; a source a day old or never read is read again in the background."""
    out = [(OWN, e) for e in _own_list()]
    now = time.time()
    for row in configured():
        s, url = sid(row["url"]), row["url"]
        doc = _cached(s)
        if doc is None or now - max(doc.get("at") or 0, doc.get("tried") or 0) > FRESH:
            _read_later(url)
        out += [(s, e) for e in _entries(doc)]
    return out + _imported()


def _entries(doc):
    """A kept list's entries of the shape this module wrote (a hand-edited or damaged file loses only what is wrong)."""
    es = (doc or {}).get("entries") if isinstance(doc, dict) else None
    return [e for e in es if isinstance(e, dict) and e.get("type") in KINDS.values() and isinstance(e.get("template"), str)
            and isinstance(e.get("version"), str) and isinstance(e.get("files"), list) and e.get("how") in ("direct", "vendor", "docker")
            and all(isinstance(f, dict) and {"file", "md5", "size"} <= set(f) for f in e["files"])] if isinstance(es, list) else []


def entry_id(s, e):
    return f"{s}:{e['type']}:{e['template']}-{e['version']}"


def image_name(e):
    """The name the image has once here, as the image list names it (store.images_installed, the container store)."""
    return {"qemu": f"{e['template']}-{e['version']}", "iol": e["version"] + ".bin", "dynamips": e["version"] + ".image"}.get(e["type"]) or e.get("image")


def find(eid):
    return next(((s, e) for s, e in all_entries() if entry_id(s, e) == eid), None)


def rows():
    """The sources as the settings page lists them: twinax's own first."""
    import store
    own = _own_list()
    out = [{"id": OWN, "url": None, "name": "twinax lab", "fixed": True, "count": len(own), "at": None, "error": None, "reading": False}]
    out += [r for r in [store.index_row()] if r]          # this server's own index, where it has one
    for row in configured():
        doc = _cached(sid(row["url"])) or {}
        out.append({"id": sid(row["url"]), "url": row["url"], "name": row["url"], "fixed": False, "count": len(_entries(doc)),
                    "at": doc.get("at"), "error": doc.get("error"), "problems": len(doc.get("problems") or []),
                    "reading": row["url"] in _reading})
    for n in _imported_ids():                            # appliance files imported by hand
        es = _entries(_cached(n))
        out.append({"id": n, "url": None, "name": "Appliance file: " + str((es[0] if es else {}).get("product") or n), "fixed": False,
                    "count": len(es), "at": (_cached(n) or {}).get("at"), "error": None, "problems": 0, "reading": False})
    return out


# ---------------------------------------------------------------- getting an entry
def spec_of(e):
    """What the fetch job needs: the upload it fills (kind, template, version name) and the files."""
    return {"kind": e["type"], "template": e["template"], "name": e["version"], "files": e["files"]}


def start_fetch(eid, e, python=sys.executable):
    import store
    if any(j["image_id"] == eid and j["proc"].poll() is None for j in core.jobs.values()):
        raise Fail(409, "that image is already downloading")
    tpl = store.templates()
    if e["type"] == "qemu" and e["template"] not in tpl:
        raise Fail(409, f"twinax has no device type {e['template']} yet: add it as a device type first")
    if e["type"] == "qemu" and (tpl[e["template"]] or {}).get("type") not in (None, "qemu"):
        raise Fail(409, f"the device type {e['template']} runs another kind of image: this one cannot be used with it")
    name = image_name(e)
    if (e["type"], name) in {(i["type"], i["name"]) for i in core.images_installed()}:
        raise Fail(409, f"{name} is already installed")
    jid = f"{int(time.time())}-source-{re.sub(r'[^A-Za-z0-9]', '_', name)}"
    os.makedirs(core.DATA, exist_ok=True)
    log = os.path.join(core.DATA, f"pull-{jid}.log")
    proc = core.subprocess.Popen([python, os.path.abspath(__file__), "fetch", json.dumps(spec_of(e))], stdout=open(log, "a"),
                                 stderr=core.subprocess.STDOUT, env={**os.environ, "TWINAX_JOB": "1"})
    core.jobs[jid] = {"proc": proc, "type": e["type"], "image_id": eid, "name": name, "log": log,
                      "started": time.time(), "total": sum(f["size"] for f in e["files"]), "path": None}
    return {"job": jid, "name": name}


def _unpack(path, f, out):
    """The packed download at `path` -> the file `out` (written as it is read)."""
    kind = f["compression"]
    if kind == "zip":
        with zipfile.ZipFile(path) as z:
            names = [i for i in z.infolist() if not i.is_dir()]
            hit = next((i for i in names if os.path.basename(i.filename) == f["file"]), names[0] if len(names) == 1 else None)
            if hit is None:
                raise SourceError(f"the archive does not hold {f['file']}")
            src = z.open(hit)
            _copy(src, out, f["size"])
        return
    opener = {"gzip": gzip.open, "bzip2": bz2.open, "xz": lzma.open}.get(kind)
    if not opener:
        raise SourceError(f"{f['file']} is packed as {kind}, which twinax cannot unpack: download and upload it")
    with opener(path, "rb") as src:
        _copy(src, out, f["size"])


def _copy(src, out, size):
    got = 0
    with open(out, "wb") as o:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            got += len(chunk)
            if got > size:
                raise SourceError("the file is larger than its list says: nothing was installed")
            o.write(chunk)


def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(f, part, say, opener=None):
    """One file of an entry into the upload's part file, checked against its size and md5."""
    req = urllib.request.Request(f["url"], headers={"User-Agent": "twinax-lab"})
    packed = part + ".packed" if f["compression"] else part
    try:
        with (opener or urllib.request.urlopen)(req, timeout=120) as r:
            total = int(r.headers.get("Content-Length") or 0) or f["size"]
            got, shown = 0, -1
            with open(packed, "wb") as o:
                for chunk in iter(lambda: r.read(1 << 20), b""):
                    got += len(chunk)
                    if got > max(total, f["size"]) * 2 + (1 << 20):
                        raise SourceError("the download is far larger than its list says: stopped, nothing was installed")
                    o.write(chunk)
                    pct = min(99, 100 * got // total)
                    if pct != shown:
                        shown = pct
                        say(f"{f['file']}: {pct}%")
        if f["compression"]:
            say(f"unpacking {f['file']}")
            _unpack(packed, f, part)
    finally:
        if packed != part and os.path.exists(packed):
            os.remove(packed)
    if os.path.getsize(part) != f["size"]:
        raise SourceError(f"{f['file']} is not the size its list says: nothing was installed")
    if _md5(part) != f["md5"]:
        raise SourceError(f"{f['file']} does not match its checksum: nothing was installed")


def fetch(spec, opener=None):
    """The job: an upload of the store filled from the links, then finished as an upload is (conversion, checks, placement).
    `spec`: spec_of(entry), as JSON text."""
    sys.path.insert(0, HERE)
    import store
    spec = json.loads(spec)
    files = spec["files"]
    up = store.create_upload({"kind": spec["kind"], "name": spec["name"], "template": spec["template"],
                              "files": [{"filename": f["file"], "size": f["size"], "dest": f.get("dest")} for f in files],
                              "packed": max([f["size"] for f in files if f.get("compression")] or [0])})["id"]   # one packed at a time
    try:
        for i, f in enumerate(files):
            n = f"file {i + 1} of {len(files)}, " if len(files) > 1 else ""
            download(f, store._part_path(up, i), lambda line: print(n + line, flush=True), opener)
        store.finish_upload_worker(up, False)
    except BaseException:
        try:
            _, _, data = store._upload_meta(up)
            store._remove_upload_files(up, data)
        except Exception:
            pass
        raise


# ---------------------------------------------------------------- routes
def _route_rows(c):
    core.need_admin(c.user)
    return {"sources": rows()}


def _route_add(c):
    core.need_admin(c.user)
    url = str(c.body.get("url") or "").strip()
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.netloc or len(url) > 2000:
        raise Fail(400, "a source is an http or https address")
    if any(r["url"] == url for r in configured()):
        raise Fail(409, "that source is already in the list")
    doc = read(url)                                # outside the lock: a slow source holds no other change
    if doc.get("error") and not doc.get("entries"):
        with _list_lock:                         # not kept: what its read wrote goes too
            if not any(r["url"] == url for r in configured()):
                with contextlib.suppress(OSError):
                    os.remove(_cache_path(sid(url)))
        raise Fail(400, f"{url}: {doc['error']}")
    with _list_lock:
        have = configured()
        if any(r["url"] == url for r in have):
            raise Fail(409, "that source is already in the list")
        _save_list(have + [{"url": url, "added": int(time.time())}])
    return {"sources": rows(), "count": len(doc["entries"])}


def _route_remove(c):
    core.need_admin(c.user)
    url, fid = str(c.body.get("url") or ""), str(c.body.get("id") or "")
    if fid:                                      # an appliance file imported by hand: only its kept list
        if fid not in _imported_ids():
            raise Fail(404, "no such source")
        with contextlib.suppress(FileNotFoundError):     # removed meanwhile (another tab): the same end
            os.remove(_cache_path(fid))
        return {"sources": rows()}
    with _list_lock:
        have = configured()
        if not any(r["url"] == url for r in have):
            raise Fail(404, "no such source")
        _save_list([r for r in have if r["url"] != url])
    try:
        os.remove(_cache_path(sid(url)))
    except OSError:
        pass
    return {"sources": rows()}


def _route_refresh(c):
    core.need_admin(c.user)
    for row in configured():
        _read_later(row["url"])
    return {"sources": rows()}


def _route_get(c):
    """Install one entry: a container is pulled, a direct one downloaded (a job), a vendor one says where to get it."""
    core.need_admin(c.user)
    eid = str(c.body.get("id") or "")
    hit = find(eid)
    if not hit:
        raise Fail(404, "that image is no longer in its source's list")
    s, e = hit
    if e["how"] == "docker":
        import store
        return store.docker_pull(types.SimpleNamespace(user=c.user, body={"image": e["image"]}))
    if e["how"] == "vendor":
        return {"vendor": e.get("vendor_url"), "files": e["files"], "template": e["template"], "version": e["version"], "type": e["type"],
                "name": image_name(e)}
    return start_fetch(eid, e)


def add_type(e, replace=False):
    """The device type an appliance entry's settings make, kept as one of the admin's own."""
    import devdefs
    import store
    if not e.get("settings"):
        raise Fail(400, "this image comes with no device settings")
    name, tpl = e["template"], store.templates()
    if name in tpl and (tpl[name] or {}).get("type") not in (None, e["type"]):
        raise Fail(409, f"twinax has a device type named {name} of another kind: this appliance cannot be added under that name")
    if name in tpl and not replace:
        return {"name": name, "added": False}
    if name not in tpl and store.ready_made(name):
        raise Fail(409, f"{name} is the name of a device twinax brings: this appliance cannot be added under that name")
    doc = devdefs.doc_of_template(store.check_template(dict(e["settings"]), (*store.TEMPLATE_TYPES,)))
    store._write_custom(name, doc, new=name not in {t["name"] for t in store.custom_list()})
    return {"name": name, "added": True}


def _route_type(c):
    """POST {id} (an entry of a source) or {text} (an appliance file): its settings become a device type; answered with
    the versions it offers, each with how it is got (the same step: Install, or the vendor's page and an upload)."""
    core.need_admin(c.user)
    b = c.body
    if b.get("text") is not None:
        text = str(b["text"])
        if len(text.encode()) > MEMBER_MAX:
            raise Fail(400, "an appliance file is at most 1 MB")
        try:
            d = json.loads(text)
            entries = _parse_doc(d) if isinstance(d, dict) and "registry_version" in d else None
        except (ValueError, SourceError) as e:
            raise Fail(400, f"this appliance file cannot be used: {e}")
        if not entries:
            raise Fail(400, "this appliance file offers no image this server can run")
        sid_ = "file-" + hashlib.sha1(text.encode()).hexdigest()[:12]
    else:
        hit = find(str(b.get("id") or ""))
        if not hit:
            raise Fail(404, "that image is no longer in its source's list")
        sid_, e = hit
        entries = [x for s, x in all_entries() if s == sid_ and x["template"] == e["template"]]
    made = add_type(entries[0], bool(b.get("replace")))
    if b.get("text") is not None:                 # kept only once its type is in place (a refused file is not a source)
        _remember(sid_, entries)
    return {**made, "versions": [{"id": entry_id(sid_, x), "version": x["version"], "how": x["how"], "type": x["type"],
                                  "files": x["files"], "vendor_url": x.get("vendor_url")} for x in entries]}


def _remember(s, entries):
    """An appliance file imported by hand is kept as a source of its own (file-<hash>): its versions stay gettable."""
    import durable
    os.makedirs(os.path.dirname(_cache_path(s)), exist_ok=True)
    durable.write(_cache_path(s), json.dumps({"url": None, "at": int(time.time()), "entries": entries, "error": None}))


def _imported_ids():
    try:
        return sorted(n[:-5] for n in os.listdir(os.path.join(_data(), "image-sources")) if re.fullmatch(r"file-[0-9a-f]{12}\.json", n))
    except OSError:
        return []


def _imported():
    return [(n, e) for n in _imported_ids() for e in _entries(_cached(n))]


EXTRA_ROUTES[("GET", "/store/sources")] = _route_rows
EXTRA_ROUTES[("POST", "/store/sources/add")] = _route_add
EXTRA_ROUTES[("POST", "/store/sources/remove")] = _route_remove
EXTRA_ROUTES[("POST", "/store/sources/refresh")] = _route_refresh
EXTRA_ROUTES[("POST", "/store/sources/get")] = _route_get
EXTRA_ROUTES[("POST", "/store/sources/type")] = _route_type


def main(argv):
    if len(argv) == 2 and argv[0] == "fetch":
        try:
            fetch(argv[1])
        except Exception as e:
            print("Failed: " + str(getattr(e, "msg", None) or e)[-300:], flush=True)
            return 1
        print("Image installed", flush=True)
        return 0
    print("imagesources.py fetch '<spec as JSON>'", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

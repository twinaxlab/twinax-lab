"""Image catalogue: products, names, icons.

Groups the installed images by product. A product is a device definition (devdefs, plus the
admin's own in the custom folder), so the names and icons match what "Add a node" shows; the bundled naming table and
the folder prefix are fallbacks.
"""
import contextlib, errno, fcntl, functools, glob, hashlib, io, json, logging, lzma, os, posixpath, re, shutil, subprocess, sys, tarfile, tempfile, threading, time, uuid, zipfile, zlib

import core, durable, imagepaths, labpath, labstore
from core import EXTRA_ROUTES, Fail

CUSTOM_DIR = os.path.join(core.DATA, "devices")   # the admin's own device definitions, in devdefs' format (D3)
_said = set()


def _say_once(key, text):
    if key not in _said:
        _said.add(key)
        print("store: " + text, flush=True)
NAMING = os.path.join(os.path.dirname(os.path.abspath(__file__)), "naming.json")
CONTAINERS = [   # small, useful images for twin labs: (image, product, vendor)
    ("alpine:3.20", "Alpine Linux host", "Alpine"), ("nicolaka/netshoot:latest", "Netshoot network toolbox (tcpdump, iperf3, nmap, curl)", "Netshoot"),
    ("quay.io/frrouting/frr:10.2.1", "FRRouting router (BGP, OSPF, IS-IS)", "FRRouting"), ("networkstatic/iperf3:latest", "iperf3 traffic generator", "iperf3"),
    ("nginx:alpine", "Nginx web server", "Nginx"), ("ubuntu:24.04", "Ubuntu 24.04", "Ubuntu"), ("python:3.12-alpine", "Python 3.12", "Python"),
    ("instrumentisto/nmap:latest", "Nmap scanner", "Nmap"), ("kalilinux/kali-rolling:latest", "Kali Linux (large)", "Kali")]
# twinax's own image store, no container engine: registry.py answers the `docker` words used here with the same output
# (pull, images, rmi, search, load; lane L5).
DOCKER = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "registry.py")]
CATEGORY = (("firewall", "Firewalls"), ("switch", "Switches"), ("router", "Routers"), ("server", "Servers"), ("pc-", "Hosts"),
            ("desktop", "Hosts"), ("wlc", "Wireless"), ("access", "Wireless"))
# F63: a product whose icon names no category gets one from the words of its name (curated data, first match wins:
# a firewall that also routes is a firewall). What none of these name stays "Other", and is still found by search.
CATEGORY_WORDS = (
    ("Firewalls", ("firewall", "fortigate", "fortios", "asav", "asa", "paloalto", "pan-os", "panos", "pfsense", "opnsense", "sophos", "checkpoint",
                   "check point", "vsrx", "srx", "ngfw", "utm", "waf", "fortiweb", "sonicwall", "barracuda", "untangle", "clearos", "ips", "ids")),
    ("Load balancers", ("load balancer", "loadbalancer", "big-ip", "bigip", "f5", "netscaler", "citrix adc", "a10", "kemp", "haproxy", "avi")),
    ("SD-WAN and WAN", ("sd-wan", "sdwan", "viptela", "vedge", "vsmart", "vbond", "vmanage", "velocloud", "silver peak", "silverpeak", "riverbed",
                        "steelhead", "versa", "fortiwan", "wan optim")),
    ("Wireless", ("wlc", "wireless", "access point", "aruba controller", "mobility")),
    ("Switches", ("switch", "nxos", "nx-os", "nxosv", "nx-osv", "nexus", "n9k", "n9kv", "vqfx", "veos", "ceos", "cumulus", "sonic", "aos-cx", "arubaos-cx", "dell os10",
                  "os10", "l2", "iosvl2", "vios-l2", "exos", "cat9k", "catalyst")),
    ("Routers", ("router", "vios", "iosv", "csr", "c8000", "cat8000", "xrv", "iosxr", "ios xr", "xrd", "vmx", "mx", "mikrotik", "routeros", "chr",
                 "vyos", "c7200", "c3725", "c3745", "c2691", "c1700", "iol", "l3", "edgerouter", "frr", "openwrt", "huawei ne", "ne40", "sros", "nokia",
                 "junos", "vjunos", "ios-xe", "iosxe")),
    ("Security tools", ("kali", "parrot", "security onion", "securityonion", "wazuh", "splunk", "elastic", "siem", "zeek", "suricata", "snort",
                        "nessus", "openvas", "greenbone", "metasploit", "remnux", "flare", "honeypot", "t-pot", "tpot")),
    ("Voice", ("cucm", "callmanager", "unity", "cme", "voip", "asterisk", "freepbx", "phone")),
    ("Management", ("netbox", "librenms", "zabbix", "nagios", "observium", "prometheus", "grafana", "awx", "ansible", "tower", "dnac", "dna center",
                    "ise", "prime", "cloudvision", "nso", "nms", "monitor")),
    ("Hosts", ("desktop", "win10", "win11", "windows 10", "windows 11", "windows 7", "win7", "workstation", "vpcs", "client", "webterm", "pc")),
    ("Servers", ("server", "windows", "linux", "ubuntu", "debian", "centos", "rocky", "alma", "fedora", "rhel", "suse", "freebsd", "alpine",
                 "dns", "dhcp", "mail", "web", "nginx", "apache", "proxy", "squid", "database", "mysql", "postgres", "radius", "ldap")),
)
_cache = {}


def _vendor():
    try:
        with open("/proc/cpuinfo") as f:
            return "AuthenticAMD" if "AuthenticAMD" in f.read(4000) else "GenuineIntel"
    except OSError:
        return "GenuineIntel"


def _yaml_load(text):
    """A YAML text: PyYAML where it is installed, else twinax's own reader (a master has no PyYAML: full review A4)."""
    try:
        import yaml
    except ImportError:
        from labyaml.yamlsub import loads
        return loads(text)
    return yaml.safe_load(text)


def _custom_doc(name):
    """The admin's own definition `name` (devdefs' format), or None."""
    if not TPL_NAME.fullmatch(str(name or "")):
        return None
    try:
        with open(os.path.join(CUSTOM_DIR, name + ".yaml"), encoding="utf-8") as f:
            d = _yaml_load(f.read())
    except Exception:                         # unreadable: not listed, never a failed catalogue
        return None
    return d if isinstance(d, dict) and isinstance(d.get("display"), dict) else None


def _definition(name):
    """One definition as devdefs.get gives it (flat fields): the admin's own first, then the built-in one."""
    d = _custom_doc(name)
    if d is not None:
        defaults, variants = d.get("defaults") or {}, d.get("variants") or {}
        vendor = "amd" if _vendor() == "AuthenticAMD" else "intel"
        mine = variants.get(vendor, variants.get("intel" if vendor == "amd" else "amd", {})) if isinstance(variants, dict) else None
        if not isinstance(defaults, dict) or not isinstance(variants, dict) or not isinstance(mine or {}, dict):   # a hand-edited file of the wrong shape: that
            _say_once("def " + name, f"device definition {name} left out (defaults or variants is not a mapping)")   # one
            return None                                                          # left out, never the whole list (C22)
        fields = {"type": d.get("kind"), **(d.get("display") or {}), **defaults}
        fields.update(mine or {})
        return fields
    try:
        import devdefs
        return devdefs.get(name, _vendor())
    except (ImportError, ValueError, KeyError, TypeError):     # a hand-edited definition missing a section (review D10a)
        return None


def _whole(v):
    """A definition's CPU count or memory in MB as a whole number above 0, or None (absent, 0 or not a number)."""
    try:
        n = int(str(v).strip())
    except ValueError:
        return None
    return n if n > 0 else None


def whole_device(key, tpl):
    """For an image that is one part of a device of several (vMX, vQFX, SR OS distributed, l6d_multivm.BUNDLES): that
    device's name and what it takes with one of each part, {name, cpu, ram} (None where a part does not say); else None.
    A part's own numbers would be 2 to 3 times too low for the device a lab adds (review of G5 part 2)."""
    import l6d_multivm
    for b in l6d_multivm.BUNDLES.values():
        for v in b["variants"]:
            rows = [tpl.get(p["family"].lower()) or {} for p in v["parts"]]
            if key in (p["family"].lower() for p in v["parts"]):
                total = lambda k: sum(r[k] for r in rows) if all(r.get(k) for r in rows) else None
                return {"name": b["name"], "cpu": total("cpu"), "ram": total("ram")}
    return None


def _row(fields, key):
    desc = str(fields.get("description") or fields.get("name") or key)
    # what a new device of the type gets, shown with its images so the admin knows what each takes (owner 12-25)
    return {"product": desc, "vendor": desc.split()[0] if desc.split() else key, "icon": str(fields.get("icon") or ""),
            "type": str(fields.get("type") or "qemu"), "note": str(fields.get("note") or ""),
            "cpu": _whole(fields.get("cpu")), "ram": _whole(fields.get("ram"))}


def templates():
    """{key: {product, vendor, icon, type}}: twinax's device definitions (devdefs) and the admin's own (CUSTOM_DIR)."""
    if "tpl" not in _cache:
        out = {}
        try:
            import devdefs
            for key in devdefs.names():
                try:
                    d = devdefs.get(key, _vendor())
                except (ValueError, KeyError, TypeError) as e:   # a hand-edited file missing kind/display/defaults:
                    _say_once("def " + key, f"device definition {key} left out ({type(e).__name__}: {e})")   # never the
                    continue                                                                               # whole list (review D10a)
                if d:
                    out[key.lower()] = _row(d, key)
        except ImportError:
            pass
        for f in sorted(glob.glob(os.path.join(CUSTOM_DIR, "*.yaml"))):
            key = os.path.basename(f)[:-5]
            d = _definition(key) if TPL_NAME.fullmatch(key) else None
            if d:
                out[key.lower()] = _row(d, key)
        _cache["tpl"] = out
    return _cache["tpl"]


def naming():
    if "names" not in _cache:
        try:
            _cache["names"] = json.load(open(NAMING))
        except (OSError, ValueError):
            _cache["names"] = {}
    return _cache["names"]


# The vendors people know, by the words that name them (F26/F42: the filter lists these, never a word cut from a file name).
VENDORS = {"cisco": "Cisco", "juniper": "Juniper", "arista": "Arista", "fortinet": "Fortinet", "fortigate": "Fortinet",
           "paloalto": "Palo Alto Networks", "palo": "Palo Alto Networks", "pan": "Palo Alto Networks", "checkpoint": "Check Point",
           "mikrotik": "MikroTik", "vyos": "VyOS", "nokia": "Nokia", "huawei": "Huawei", "aruba": "Aruba", "hpe": "HPE", "dell": "Dell",
           "extreme": "Extreme Networks", "f5": "F5", "bigip": "F5", "citrix": "Citrix", "sophos": "Sophos", "pfsense": "Netgate",
           "opnsense": "OPNsense", "ubiquiti": "Ubiquiti", "edgerouter": "Ubiquiti", "cumulus": "NVIDIA", "sonic": "SONiC",
           "frr": "FRRouting", "frrouting": "FRRouting", "linux": "Linux", "ubuntu": "Canonical", "debian": "Debian", "alpine": "Alpine",
           "kali": "Kali", "centos": "CentOS", "rocky": "Rocky Linux", "windows": "Microsoft", "win": "Microsoft", "microsoft": "Microsoft",
           "vsrx": "Juniper", "vmx": "Juniper", "vqfx": "Juniper", "veos": "Arista", "ceos": "Arista", "xrv": "Cisco", "csr": "Cisco",
           "nxos": "Cisco", "asav": "Cisco", "vios": "Cisco", "iosv": "Cisco", "iol": "Cisco", "c7200": "Cisco", "c3725": "Cisco",
           "openwrt": "OpenWrt", "zeek": "Zeek", "suricata": "OISF", "wazuh": "Wazuh", "splunk": "Splunk", "elastic": "Elastic",
           "netbox": "NetBox Labs", "gns3": "GNS3", "vpcs": "VPCS"}
OTHER = "Other"


def vendor_clean(raw, name=""):
    """A curated vendor for `raw` (a template's vendor, or the first word of a name), from its words or the product name's;
    "Other" when none is known. Never a fragment, a file name or a registry host (F26)."""
    for text in (raw or "", name or ""):
        for w in re.split(r"[^a-z0-9]+", text.lower()):
            if w in VENDORS:
                return VENDORS[w]
    clean = (raw or "").strip()
    if clean in VENDORS.values():
        return clean
    return OTHER


def product_of(name, kind):
    """(key, info) for an image folder or file name."""
    low, tpl = name.lower(), templates()
    if kind == "iol":
        own = tpl.get("iol") or {}
        return "iol", {"product": "Cisco IOL (IOS on Linux)", "vendor": "Cisco", "icon": own.get("icon", ""), "type": "iol",
                       "cpu": own.get("cpu"), "ram": own.get("ram")}
    best = max((k for k in tpl if low.startswith(k + "-") or low == k), key=len, default=None)
    if best:
        return best, tpl[best]
    prefix = re.split(r"[-_.]", low, 1)[0]
    if prefix in tpl:                                   # dynamips files such as c7200-adventerprisek9-mz.bin
        return prefix, tpl[prefix]
    label = naming().get(prefix) or prefix.replace("_", " ").title()
    return prefix, {"product": label, "vendor": label.split()[0], "icon": "", "type": kind}


def category_of(info, key=""):
    icon = (info.get("icon") or "").lower()
    hit = next((label for needle, label in CATEGORY if needle in icon), None)
    if hit:
        return hit
    words = " " + re.sub(r"[_/.:]+", " ", f"{info.get('product') or ''} {key} {icon}".lower()) + " "
    for label, needles in CATEGORY_WORDS:
        for n in needles:      # a whole word or a word start ("vios-15" names vios), never inside another word ("mx" in "mxsomething")
            if re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z])", words):
                return label
    return OTHER


# F75: the index of images that can be downloaded, with what is known about it. "none": no index is set up (the public
# version has no remote index): not an error. "unavailable": an index exists but cannot be read and none was read
# before. "stale": it cannot be read now; the last one read is used, with its age. "complete": read as it is.




def index_row():
    """The public version has no index of its own: Image sources lists the image lists only."""
    return None


def index_state():
    """The public version has no download index: installed and uploaded images only."""
    return [], {"state": "none", "message": "No download source is set up. Upload images with Add an image."}


_docker = {"at": 0, "set": set()}
_lab_files = {}                                        # lab file -> (mtime_ns, {container images its devices use})


def lab_docker_images():
    """Container images some lab's devices use, read from every lab file (the Trash too: a trashed lab may come back).
    Each file is read again only when it changed."""
    seen, out = set(), set()
    for root, _, files in os.walk(core.LABS):
        for f in files:
            p = os.path.join(root, f)
            if not labpath.names_lab(f) or labpath.foreign(p):        # one still in the older format uses its images too
                continue
            seen.add(p)
            try:
                m = os.stat(p).st_mtime_ns
                hit = _lab_files.get(p)
                if not hit or hit[0] != m:
                    imgs = {n.get("image") for n in labstore.tree(p).iter("node") if n.get("type") == "docker" and n.get("image")}
                    hit = _lab_files[p] = (m, imgs)
                out |= hit[1]
            except (OSError, ValueError):
                continue
    for p in set(_lab_files) - seen:
        _lab_files.pop(p, None)
    return out


def is_lab_image(image, used):
    """`image` (repository:tag) is what a device names, with or without its :latest."""
    base = image[:-7] if image.endswith(":latest") else image
    return image in used or base in used or base + ":latest" in used


def _got_file():
    return os.path.join(core.DATA, "container-images.json")


def got_here():
    """The container images someone installed through twinax (a download or an upload): twinax's own to list and remove,
    also before a lab uses one."""
    try:
        with open(_got_file(), encoding="utf-8") as f:
            d = json.load(f)
        return {str(i) for i in d} if isinstance(d, list) else set()
    except (OSError, ValueError):
        return set()


def note_got(*images, gone=False):
    """Keep that list. An upload is finished by a process of its own, so the lock is the file's. A list that cannot be written
    never fails the download: the image is listed once a lab uses it."""
    try:
        with open(_got_file() + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            now = got_here()
            new = now - set(images) if gone else now | set(images)
            if new != now:
                tmp = f"{_got_file()}.{uuid.uuid4().hex}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(sorted(new), f)
                os.replace(tmp, _got_file())
    except OSError:
        logging.exception("the list of installed container images was not written")


def docker_present(fresh=False):
    """Container images on the host. `docker images` costs ~40 ms and the page polls; changes come from pulls and removals."""
    busy = any(j["proc"].poll() is None for j in core.jobs.values())
    # also right after a download ends, seen or not while it ran (G4 live proof: a pull that ended between two reads
    # was shown as not here for up to 30 s)
    ended = {jid for jid, j in core.jobs.items() if j["proc"].poll() is not None}
    if fresh or busy or _docker.get("busy") or ended != _docker.get("ended") or time.time() - _docker["at"] > 30:
        out = core.subprocess.run(DOCKER + ["images", "--format", "{{.Repository}}:{{.Tag}}"], capture_output=True, text=True).stdout
        _docker.update(at=time.time(), set=set(out.split()), ended=ended)
    _docker["busy"] = busy
    return _docker["set"]


def source_entries():
    """[(source id, entry, image name, entry id)] the image sources offer (imagesources.py)."""
    import imagesources
    return [(s, e, imagesources.image_name(e), imagesources.entry_id(s, e)) for s, e in imagesources.all_entries()]


def tested_images():
    """The names of the images run on twinax by its makers (devices/tested.json); none when the list cannot be read."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "devices", "tested.json")) as f:
            return {n for row in json.load(f) for n in row["images"]}
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def catalogue(c):
    q = c.q
    words, vendor, kind, only = (q.get("q") or "").lower().split(), (q.get("vendor") or "").lower(), q.get("type") or "", q.get("installed") in ("1", "true")
    products, running = {}, {j["image_id"]: jid for jid, j in core.jobs.items() if j["proc"].poll() is None}
    indexed = set()
    items, source = index_state()
    have = core.images_installed()                     # twinax's image folder, and the old server's while it is there
    here = {(img["type"], img["name"]) for img in have}
    import devdefs
    defined = {n.lower() for n in devdefs.names()}       # keys are lower case (product_of); a definition may not be (128T)
    def add(name, kind_, version_entry, over=None):
        key, info = product_of(name, kind_)
        if over and key not in defined:                # a device type twinax lacks: named as its source names it
            info = {**info, **{k: v for k, v in over.items() if v}}
        p = products.setdefault((key, kind_), {"key": key, "product": info["product"], "vendor": vendor_clean(info.get("vendor"), info["product"] + " " + key), "type": kind_,
                                               # a QEMU image of a type twinax has no definition for downloads but cannot be
                                               # added to a lab (live check BD3:1, 12-14, LF-17): no Install for it
                                               "addable": kind_ != "qemu" or key in defined,
                                               "category": category_of(info, key), "cpu": info.get("cpu"), "ram": info.get("ram"),
                                               "device": whole_device(key, templates()), "versions": []})
        ver = name[len(key) + 1:] if name.lower().startswith(key + "-") and len(name) > len(key) + 1 else name
        p["versions"].append({"version": ver, **version_entry})
    for i in items:
        path = core.installed_path(i)
        meta = i.get("metadata") or {}
        indexed.add((i["type"], i["name"]))
        add(i["name"], i["type"], {"id": i["id"], "name": i["name"], "size": meta.get("total_human_size"), "bytes": meta.get("total_size"),
                                   # the index's own path is the old platform's: an image in twinax's folder is installed
                                   # too (audit 12-13, BD3-10)
                                   "installed": bool(path) and core.holds_image(path) or (i["type"], i["name"]) in here,
                                   "job": running.get(i["id"])})
    offered = {}                                       # container images the sources offer: image -> (product, vendor)
    for s, e, name, eid in source_entries():           # Settings > Image sources (G step 4)
        if e["type"] == "docker":
            offered.setdefault(name, (e.get("product") or name, e.get("vendor") or ""))
            continue
        if (e["type"], name) in indexed:               # offered twice: the first source keeps it
            continue
        indexed.add((e["type"], name))
        add(name, e["type"], {"id": eid, "name": name, "size": None, "bytes": sum(f["size"] for f in e["files"]),
                              "installed": (e["type"], name) in here, "job": running.get(eid), "source": s, "how": e["how"],
                              "vendor_url": e.get("vendor_url"), "files": e["files"], "template": e["template"],
                              "version_name": e["version"], "settings": bool(e.get("settings"))},
            {"product": e.get("product"), "vendor": e.get("vendor")})
    for img in have:                                    # every installed image
        if (img["type"], img["name"]) not in indexed:
            add(img["name"], img["type"], {"id": None, "name": img["name"], "size": None, "bytes": img["mb"] << 20, "installed": True, "job": None,
                                           **({"bad_name": img["bad_name"]} if img.get("bad_name") else {})})
    if kind in ("", "docker"):                         # container images, installed with docker pull
        present = docker_present()
        ours = lab_docker_images() | got_here()
        curated = {**offered, **{i: (product, maker) for i, product, maker in CONTAINERS}}
        # one product per repository (alpine once, with its versions). What the host holds for other work and no lab uses
        # is not twinax's to show or to remove: left out (look list row 5; audit 12-02 listed it read-only)
        for image in sorted(set(curated) | {i for i in present if "<none>" not in i and is_lab_image(i, ours)}):
            repo, _, tag = image.rpartition(":") if ":" in image.rsplit("/", 1)[-1] else (image, "", "latest")
            product, maker = next((v for i, v in curated.items() if i.rsplit(":", 1)[0] == repo), (repo, ""))
            p = products.setdefault((repo, "docker"), {"key": repo, "product": product, "vendor": vendor_clean(maker, product), "type": "docker", "addable": True,
                                                       "category": "Containers", "versions": []})
            p["versions"].append({"version": tag, "id": image, "name": image, "size": None, "bytes": None, "job": running.get(image),
                                  "installed": image in present or (image.endswith(":latest") and image[:-7] in present)})
    out, tested = [], tested_images()
    for p in products.values():
        for v in p["versions"]:
            if v["name"] in tested:
                v["tested"] = True
        text = (p["vendor"] + " " + p["product"]).lower()
        if vendor and p["vendor"].lower() != vendor or kind and p["type"] != kind:
            continue
        vs = [v for v in p["versions"] if not only or v["installed"]]
        if words and not all(w in text for w in words):
            vs = [v for v in vs if all(w in (text + " " + v["name"].lower()) for w in words)]
        if not vs:
            continue
        vs.sort(key=lambda v: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", v["version"].lower())], reverse=True)
        out.append({**p, "versions": vs, "installed": sum(1 for v in vs if v["installed"])})
    out.sort(key=lambda p: (-p["installed"], p["vendor"].lower(), p["product"].lower()))
    vendors = {}
    for p in products.values():
        vendors[p["vendor"]] = vendors.get(p["vendor"], 0) + len(p["versions"])
    cats = sorted({p["category"] for p in products.values()}, key=lambda c: (c == OTHER, c.lower()))     # "Other" last
    return {"products": out, "vendors": sorted(vendors, key=lambda v: (-vendors[v], v.lower())),
            "categories": cats, "total_images": sum(len(p["versions"]) for p in out), "source": source}


EXTRA_ROUTES[("GET", "/store/catalogue")] = catalogue


# ---------------------------------------------------------------- device image uploads
# staged inside the image folder's own filesystem: the finished file is renamed into place, never copied across two
# filesystems (EXDEV, full review 12-06, D8); a backup or copy of the images leaves it out
UPLOAD_ROOT = os.path.join(imagepaths.IMAGES_ROOT, ".twinax-upload")
UPLOAD_CHUNK = 32 * 1024 * 1024
UPLOAD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,120}")
_upload_lock = threading.Lock()


def validate_upload_name(name):
    if not isinstance(name, str) or not UPLOAD_NAME.fullmatch(name) or ".." in name:
        raise Fail(400, "name must use safe letters, digits, dot, underscore, plus or hyphen")
    if name.endswith((".part", ".l6e-part", ".twinax-copy")):         # the endings of folders and files still being made
        raise Fail(400, "a name cannot end in .part, .l6e-part or .twinax-copy: those mark files still being made")
    return name


def qemu_disk_name(template):
    """The disk name the device's definition names (its QEMU options), else virtioa.qcow2."""
    d = _definition(template)
    if d:
        text = " ".join(str(d.get(k) or "") for k in ("qemu_options", "cstart", "image"))
        match = re.search(r"(?:file=|-hd[a-z]\s+)\"?([A-Za-z0-9._-]+\.qcow2)", text, re.I)
        if match:
            return os.path.basename(match.group(1))
    return "virtioa.qcow2"


CONVERT_EXT = (".img", ".vmdk", ".raw", ".vdi", ".vhd", ".vhdx")    # VirtualBox and Hyper-V/VMware disks too (L6g)
QEMU_EXT = (".qcow2", ".iso", ".ova") + CONVERT_EXT                   # .ova: a whole appliance, each disk converted (l6g_vmdisk)
MAX_UPLOAD_FILES = 8
CONVERT_FORMATS = ("raw", "vmdk", "qcow2", "vpc", "vdi", "vhdx")


def qemu_dest_name(filename, dest=None, default=None):
    """Destination file name inside the QEMU image folder: an explicit disk name, or cdrom.iso for an ISO."""
    ext = os.path.splitext(filename.lower())[1]
    if ext not in QEMU_EXT:
        raise Fail(400, "QEMU uploads must be .qcow2, .img, .vmdk, .vdi, .vhd, .vhdx, .raw, .ova or .iso")
    if ext == ".iso":
        if dest not in (None, "cdrom.iso"):
            raise Fail(400, "an ISO is stored as cdrom.iso")
        return "cdrom.iso"
    name = dest or default
    # the names a device is built from (imagepaths.DISK_NAME), in their .qcow2 form: "disk.qcow2" was taken, then the
    # device had no disk (audit 12-13, BD3-17)
    if not isinstance(name, str) or not name.endswith(".qcow2") or not imagepaths.DISK_NAME.match(name):
        raise Fail(400, "disk name must look like hda.qcow2, hdb.qcow2 or virtioa.qcow2")
    return name


def upload_destination(kind, template, name, filename, dest=None):
    """Return the path for an uploaded image file (for QEMU: the file inside the image folder), always in twinax's own
    image folder (imagepaths.dir_of): the legacy one is only read while it is there."""
    validate_upload_name(name)
    filename = os.path.basename(str(filename))
    if kind == "qemu":
        if not isinstance(template, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,40}", template):
            raise Fail(400, "choose a valid QEMU template")
        disk = qemu_dest_name(filename, dest, None if dest else qemu_disk_name(template))
        return os.path.join(_image_dir("qemu", f"{template}-{name}"), disk)
    if kind == "iol":
        if not filename.lower().endswith(".bin"):
            raise Fail(400, "IOL uploads must be a .bin image")
        return os.path.join(_image_dir("iol", "bin"), f"{name}.bin")
    if kind == "dynamips":
        if not filename.lower().endswith((".image", ".bin")):
            raise Fail(400, "Dynamips uploads must be an .image or .bin file")
        return os.path.join(_image_dir("dynamips", ""), f"{name}.image")
    if kind == "docker":
        if not filename.lower().endswith((".tar", ".tar.gz", ".tgz")):
            raise Fail(400, "Docker uploads must be a tar archive")
        return None
    raise Fail(400, "kind must be qemu, iol, dynamips or docker")


def _image_dir(kind, image):
    try:
        return imagepaths.dir_of(kind, image)
    except ValueError:
        raise Fail(400, "name must use safe letters, digits, dot, underscore, plus or hyphen")


def _upload_paths(upload_id):
    if not re.fullmatch(r"[0-9a-f]{32}", str(upload_id)):
        raise Fail(404, "no such upload")
    return os.path.join(UPLOAD_ROOT, upload_id + ".part"), os.path.join(UPLOAD_ROOT, upload_id + ".json")


def _upload_meta(upload_id):
    part, meta = _upload_paths(upload_id)
    try:
        with open(meta) as f:
            data = json.load(f)
    except (OSError, ValueError):
        raise Fail(404, "no such upload")
    return part, meta, data


def _taken(destination):
    """An image is in the upload's place (imagepaths.taken: an empty folder a failed download left gives way)."""
    return imagepaths.taken(destination)


def _upload_target(data):
    return os.path.dirname(data["destination"]) if data["kind"] == "qemu" else data["destination"]


def _upload_storage_paths(kind, destination):
    if kind == "docker":
        import registry
        path = registry.DEFAULT_ROOT                   # where twinax's image store keeps what `load` takes in
    else:
        path = os.path.dirname(destination)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return tuple(dict.fromkeys((UPLOAD_ROOT, path)))


def _part_path(upload_id, index=0):
    return os.path.join(UPLOAD_ROOT, upload_id + (".part" if index == 0 else f".part{index}"))


SWEEP_S = 86400
STAGE_NAME = re.compile(r"(?:/\.twinax-upload-|(?<=[^/])\.twinax-backup-)([0-9a-f]{32})$")


def _sweep_stages(paths, busy):
    """What an install that was cut left beside the images (final audit B-16): the half image goes; the image it was
    replacing comes back when its place is empty."""
    for p in paths:
        uid = STAGE_NAME.search(p).group(1)
        if uid in busy:
            continue
        old = p[:-len(".twinax-backup-" + uid)] if ".twinax-backup-" in p else None
        try:
            if old and not os.path.lexists(old):
                os.replace(p, old)
            elif os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
            else:
                os.remove(p)
        except OSError as e:
            logging.warning("left by an upload that was cut, not removed: %s (%s)", p, e)


def sweep_uploads(now=None):
    """Uploads nobody finished (a closed tab, a cut link) go once their last file is a day old and no job finishes them:
    their parts stayed for good (audit 12-13, BD3-16). A job still listed keeps its log: the Images page reads why it failed
    there (BD3-N6). At the service's start and at each new upload; never in a job, a process of its own that knows no
    other's: it would take away the image another one converts. -> the ids removed."""
    if os.environ.get("TWINAX_JOB"):
        return []
    now = time.time() if now is None else now
    # listed before the jobs are: what a job starts from here on is not in it
    stages = [p for deep in ("*", "*/*") for what in (".twinax-upload-*", "*.twinax-backup-*")
              for p in glob.glob(os.path.join(glob.escape(imagepaths.IMAGES_ROOT), deep, what)) if STAGE_NAME.search(p)]
    try:
        names = os.listdir(UPLOAD_ROOT)
    except OSError:
        names = []
    jobs = list(getattr(core, "jobs", {}).values())
    runs = [j for j in jobs if j["proc"].poll() is None]
    busy = {j.get("image_id") for j in runs if j.get("type") == "upload"}
    logs = {os.path.basename(j.get("log") or "") for j in jobs}
    by_id = {}
    for n in names:
        m = re.fullmatch(r"([0-9a-f]{32})\.(?:part[0-9]*(?:\.packed)?|json|log)", n)   # .packed: a source's download (G4)
        if m and n not in logs:
            by_id.setdefault(m.group(1), []).append(os.path.join(UPLOAD_ROOT, n))
    if all(j.get("type") == "upload" for j in runs):           # another job's half image carries a name only that job knows (a
        _sweep_stages(stages, busy)                             # source's download being converted: Duet V-21): left to a later time
    gone = []
    with _upload_lock:
        for uid, paths in by_id.items():
            try:
                if uid in busy or now - max(os.path.getmtime(p) for p in paths) < SWEEP_S:
                    continue
            except OSError:
                continue
            for p in paths:
                with contextlib.suppress(OSError):
                    os.remove(p)
            gone.append(uid)
    return gone


def _disk_names(specs, template):
    """{index: disk name} for the files of one image that were given none: a file already named as a disk (virtiob.qcow2, or
    hdb.vmdk) keeps that name, the others take the device type's own names in order, a CD left out. By place alone they
    were hda, hdb: IDE disks for a type that needs VirtIO, and after a CD the only disk was the second (Duet C-405)."""
    import l6g_vmdisk
    out, taken, rest = {}, {str(s.get("dest")) for s in specs if isinstance(s, dict) and s.get("dest")}, []
    for i, s in enumerate(specs):
        if not isinstance(s, dict) or s.get("dest"):
            continue
        stem, ext = os.path.splitext(os.path.basename(str(s.get("filename") or "")).lower())
        if ext == ".iso":
            continue
        if imagepaths.DISK_NAME.match(stem + ".qcow2") and stem + ".qcow2" not in taken:
            out[i] = stem + ".qcow2"
            taken.add(out[i])
        else:
            rest.append(i)
    first = qemu_disk_name(template)
    try:
        free = [n for n in l6g_vmdisk.disk_names(first, MAX_UPLOAD_FILES) if n not in taken]
    except l6g_vmdisk.Bad:
        free = []
    for i, n in zip(rest, free):
        out[i] = n
    return out


def create_upload(body):
    sweep_uploads()
    kind, name = body.get("kind"), validate_upload_name(body.get("name"))
    if kind not in ("qemu", "iol", "dynamips", "docker"):
        raise Fail(400, "kind must be qemu, iol, dynamips or docker")
    specs = body.get("files")
    if specs is None:
        specs = [{"filename": body.get("filename"), "size": body.get("size"), "sha256": body.get("sha256"), "dest": body.get("dest")}]
    if not isinstance(specs, list) or not 1 <= len(specs) <= MAX_UPLOAD_FILES:
        raise Fail(400, f"send 1 to {MAX_UPLOAD_FILES} files")
    if len(specs) > 1 and kind != "qemu":
        raise Fail(400, "only QEMU images can have several files")
    if kind == "qemu" and body.get("template") not in templates():
        raise Fail(400, "choose a template from the existing template list")
    names = _disk_names(specs, body.get("template")) if kind == "qemu" and len(specs) > 1 else {}
    files, seen = [], set()
    for i, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise Fail(400, "each file needs filename and size")
        size = spec.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 1:
            raise Fail(400, "size must be a positive integer")
        filename = os.path.basename(str(spec.get("filename") or ""))
        if not filename:
            filename = {"qemu": "disk.qcow2", "iol": name + ".bin", "dynamips": name + ".image", "docker": "image.tar"}[kind]
        destination = upload_destination(kind, body.get("template"), name, filename, spec.get("dest") or names.get(i))
        digest, md5 = spec.get("sha256"), spec.get("md5")
        if digest is not None and digest != "" and not re.fullmatch(r"[0-9a-fA-F]{64}", str(digest)):
            raise Fail(400, "sha256 must contain 64 hexadecimal characters")
        if md5 is not None and md5 != "" and not re.fullmatch(r"[0-9a-fA-F]{32}", str(md5)):
            raise Fail(400, "md5 must contain 32 hexadecimal characters")
        if destination in seen:
            raise Fail(400, "two files have the same destination name")
        seen.add(destination)
        files.append({"filename": filename, "size": size, "sha256": str(digest).lower() if digest else None, "md5": str(md5).lower() if md5 else None,
                      "destination": destination,
                      "convert": kind == "qemu" and filename.lower().endswith(CONVERT_EXT),
                      "ova": kind == "qemu" and filename.lower().endswith(".ova")})
    total = sum(f["size"] for f in files)
    destination = files[0]["destination"]
    _may_place({"name": name, "kind": kind}, _upload_target({"kind": kind, "destination": destination}), bool(body.get("replace")))
    os.makedirs(UPLOAD_ROOT, exist_ok=True)
    packed = body.get("packed")                        # a source's packed download sits beside what it unpacks to (G4)
    room = total + (packed if isinstance(packed, int) and not isinstance(packed, bool) and packed > 0 else 0)
    if any(shutil.disk_usage(path).free < room * 1.1 for path in _upload_storage_paths(kind, destination)):
        raise Fail(507, "not enough free disk space; uploads require 10% headroom")
    upload_id = uuid.uuid4().hex
    _, meta = _upload_paths(upload_id)
    for i in range(len(files)):
        with open(_part_path(upload_id, i), "xb"):
            pass
    data = {"kind": kind, "name": name, "template": body.get("template"), "filename": files[0]["filename"],
            "size": total, "sha256": files[0]["sha256"], "replace": bool(body.get("replace")),
            "finishing": False, "destination": destination, "files": files}
    with open(meta, "x") as f:
        json.dump(data, f)
    return {"id": upload_id}


def write_upload_chunk(upload_id, offset, chunk, index=0):
    with _upload_lock:
        part, meta, data = _upload_meta(upload_id)
        if data.get("finishing"):
            raise Fail(409, "upload is already finishing")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(data["files"]):
            raise Fail(400, "no such file in this upload")
        part, size = _part_path(upload_id, index), data["files"][index]["size"]
        if not chunk or len(chunk) > UPLOAD_CHUNK or offset + len(chunk) > size:
            raise Fail(400, "chunk must be 1 to 32 MiB and fit within the declared size")
        import onewriter
        try:
            return {"received": onewriter.put_piece(part, offset, chunk)}
        except onewriter.Elsewhere:
            raise Fail(409, "wrong chunk offset")


def upload_status(upload_id):
    _, _, data = _upload_meta(upload_id)
    got = [os.path.getsize(_part_path(upload_id, i)) for i in range(len(data["files"]))]
    return {"id": upload_id, "received": sum(got), "size": data["size"], "finishing": data.get("finishing", False),
            "error": data.get("error"), "files": [{"filename": f["filename"], "received": g, "size": f["size"]} for f, g in zip(data["files"], got)]}


def _remove_upload_files(upload_id, data):
    parts = [_part_path(upload_id, i) for i in range(len(data["files"]))]
    paths = parts + [p + ".packed" for p in parts] + [_upload_paths(upload_id)[1]]   # .packed: a source's download (G4)
    for path in paths:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def cancel_upload(upload_id):
    with _upload_lock:
        _, _, data = _upload_meta(upload_id)
        if data.get("finishing"):
            raise Fail(409, "upload is already finishing")
        _remove_upload_files(upload_id, data)
    return {"cancelled": upload_id}


def waiting(upload_id):
    """Are this upload's files here, with nothing finishing them?"""
    try:
        return not _upload_meta(upload_id)[2].get("finishing")
    except (Fail, OSError, ValueError):
        return False


def _verify_upload(upload_id, data):
    for i, f in enumerate(data["files"]):
        part = _part_path(upload_id, i)
        if os.path.getsize(part) != f["size"]:
            raise Fail(400, f"uploaded size of {f['filename']} does not match")
        sums = {k: hashlib.new(k) for k in ("sha256", "md5") if f.get(k)}
        if sums:
            with open(part, "rb") as fh:
                for block in iter(lambda: fh.read(1024 * 1024), b""):
                    for h in sums.values():
                        h.update(block)
        for k, h in sums.items():
            if h.hexdigest() != f[k]:
                raise Fail(400, f"{k} of {f['filename']} does not match")


def _is_itself(name, path):
    """A disk's extent `name` is the source `path` itself: the same file, or for a disk inside an .ova (a `json:` source,
    l6g_vmdisk.offset_source) the very byte range of the .ova that source reads (qemu-img names it as its own json:)."""
    if not path.startswith("json:"):
        return os.path.realpath(name) == os.path.realpath(path)
    try:
        return name.startswith("json:") and json.loads(name[5:]) == json.loads(path[5:]).get("file")
    except (ValueError, AttributeError):
        return False


def qemu_info(path, run=subprocess.run):
    """Format and virtual size of a disk image, from qemu-img (never trusts the file extension)."""
    p = run(["qemu-img", "info", "--output=json", path], capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise RuntimeError("conversion failed: qemu-img cannot read the file: " + ((p.stderr or "").strip()[-200:] or "unknown format"))
    try:
        info = json.loads(p.stdout)
        fmt, size = info["format"], int(info["virtual-size"])
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("conversion failed: qemu-img gave no format or size")
    if fmt not in CONVERT_FORMATS:
        raise RuntimeError(f"conversion failed: unsupported source format {fmt}")
    other = _names_another(info, path)
    if other:                                        # its data would come from a file of this server (BD3-18)
        raise RuntimeError(f"refused: the image names another file to read ({other}); "
                           "upload a disk image that stands alone")
    return {"format": fmt, "virtual_size": size}


def _names_another(info, path):
    """The other file the image `path` reads, from qemu-img's `info` of it (a backing file, a data file, an extent), or None."""
    spec = info.get("format-specific") if isinstance(info.get("format-specific"), dict) else {}
    spec = spec.get("data") if isinstance(spec.get("data"), dict) else {}
    others = [info.get("backing-filename"), spec.get("data-file")] + [
        e.get("filename") for e in spec.get("extents") or [] if isinstance(e, dict) and not _is_itself(str(e.get("filename")), path)]
    return next((o for o in others if o), None)


# how the formats that can name another file begin, beside qcow2 (VMware's disks and their text descriptor, QED)
NAMES_FILES = re.compile(rb"KDMV|COWD|QED\0|(?:[ \t]*(?:#[^\r\n]*)?\r?\n)*version=[0-9]")   # a comment never takes the \r: one way per line (CodeQL #129)


def outside_file(path, run=imagepaths._qemu_img):
    """The other file of this server an upload taken as it is would read, or None. An uploaded image that names one, a host
    path for instance, let the guest read that file (audit 12-13, BD3-18): QEMU goes by the content, never by the file's
    name, so a VMware descriptor sent as hda.qcow2 or cdrom.iso counts too. A qcow2 header is read here; any other file is
    asked of qemu-img, and refused when it cannot say (without qemu-img: when its beginning is one of those formats)."""
    hdr = imagepaths.qcow2.info(path)
    if hdr is not None:
        return hdr.get("backing")
    with open(path, "rb") as f:
        head = f.read(4096)
    rc, out = run(["qemu-img", "info", "-U", "--output=json", path])
    if rc == 127 and head[:4] != imagepaths.qcow2.MAGIC and not NAMES_FILES.match(head):
        return None
    try:
        return _names_another(json.loads(out) if rc == 0 else None, path)
    except (ValueError, AttributeError):
        return "a disk image qemu-img cannot read"


def damaged(path, name, run=imagepaths._qemu_img):
    """Why a .qcow2 taken as it is cannot be a device's disk, or "": half a download, or a web page saved under that name,
    was "installed" and every device made from it stayed dark (final audit, Duet B-611). Its tables are read, not its data."""
    if not name.lower().endswith(".qcow2"):
        return ""
    if imagepaths.qcow2.info(path) is None:
        return "it is not a qcow2 disk. A raw disk: rename it to .img and add it again"
    rc, out = run(["qemu-img", "check", "-q", "-f", "qcow2", path])
    return "it is damaged or cut short: download it again and compare its checksum" if rc in (1, 2) else ""      # (3: only lost space)


def _measured(path, fmt, run):
    """The bytes `path` takes as a qcow2, by qemu-img; None when it cannot say."""
    try:
        p = run(["qemu-img", "measure", "--output=json", "-f", fmt, "-O", "qcow2", path], capture_output=True, text=True, timeout=600)
        return int(json.loads(p.stdout)["required"]) if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def plan_conversions(paths, directory, run=subprocess.run):
    """Info for every file to convert; refuses up front when the converted images cannot fit on the disk."""
    infos = [qemu_info(p, run) for p in paths]
    need, free = sum(i["virtual_size"] for i in infos), shutil.disk_usage(directory).free
    if free < need:                                  # a thin disk needs what it holds, not what it could (Duet B-604)
        need = sum(min(i["virtual_size"], _measured(p, i["format"], run) or i["virtual_size"]) for p, i in zip(paths, infos))
    if free < need:
        raise RuntimeError(f"disk full: converting needs up to {need // 1048576} MB but only {free // 1048576} MB is free")
    return infos


def convert_command(src, out, fmt):
    return ["qemu-img", "convert", "-p", "-f", fmt, "-O", "qcow2", src, out]


def convert_image(src, out, fmt, popen=subprocess.Popen):
    """Run qemu-img convert and print 'converting N%' lines (qemu-img -p prints '(12.34/100%)' with carriage returns)."""
    proc = popen(convert_command(src, out, fmt), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    tail, last, pending = "", -1, ""
    while True:
        block = proc.stdout.read(256)
        if not block:
            break
        pending = (pending + block.decode("utf-8", "replace"))[-400:]
        for m in re.finditer(r"\((\d+(?:\.\d+)?)/100%\)", pending):
            pct = int(float(m.group(1)))
            if pct != last:
                last = pct
                print(f"converting {pct}%", flush=True)
        pending = pending[pending.rfind(")") + 1:] if ")" in pending else pending
        tail = (tail + block.decode("utf-8", "replace"))[-600:]
    if proc.wait():
        text = re.sub(r"\(\d+(?:\.\d+)?/100%\)", "", tail).replace("\r", " ").strip()
        if "No space left" in text:
            raise RuntimeError("disk full while converting")
        raise RuntimeError("conversion failed: " + (text[-300:] or "qemu-img exited with an error"))


def _may_place(data, destination, replace):
    """Fail 409 when the image's name is taken, or a device's disk lies on the image it would replace. Asked before a byte is
    sent and again before it is placed (Duet B-605: an hour's upload was refused at its end and thrown away)."""
    if destination and not replace and _taken(destination):
        raise Fail(409, f"An image named {data['name']} is installed already. Turn on Replace under Advanced, or give this one another name.")
    if destination and data["kind"] == "qemu":
        core.image_free(os.path.basename(destination))


def not_iol(path):
    """Why a file cannot be an IOL image: "" when it is a Linux program for an x86 processor, which every one is."""
    with open(path, "rb") as f:
        head = f.read(20)
    if head[:4] == b"\x7fELF" and head[5:6] == b"\x01" and head[18:20] in (b"\x03\x00", b"\x3e\x00"):
        return ""
    return ("this is not an IOL image (a program for x86 Linux). An image of a c1710, c3725 or c7200 router: choose Dynamips as File kind, "
            "under Advanced")


def finish_upload(c):
    core.need_admin(c.user)
    upload_id = str(c.body.get("id", ""))
    with _upload_lock:
        part, meta, data = _upload_meta(upload_id)
        if data.get("finishing"):
            raise Fail(409, "upload is already finishing")
        _verify_upload(upload_id, data)
        why = not_iol(_part_path(upload_id)) if data["kind"] == "iol" else ""
        if why:
            raise Fail(400, why)
        replace = bool(c.body.get("replace", data.get("replace")))
        destination = _upload_target(data)
        _may_place(data, destination, replace)
        data["finishing"] = True
        data["error"] = None
        durable.write(meta, json.dumps(data))
    jid = f"{int(time.time())}-upload-{upload_id[:10]}"
    log = f"{UPLOAD_ROOT}/{upload_id}.log"
    script = "import os,sys; sys.path.insert(0, os.path.dirname(sys.argv[1])); import store; store.run_upload_worker(sys.argv[2], sys.argv[3] == '1')"
    try:
        proc = subprocess.Popen([sys.executable, "-c", script, os.path.abspath(__file__), upload_id, "1" if replace else "0"],
                                stdout=open(log, "a"), stderr=subprocess.STDOUT, env={**os.environ, "TWINAX_JOB": "1"})
    except Exception:
        data["finishing"] = False
        durable.write(meta, json.dumps(data))
        raise
    core.jobs[jid] = {"proc": proc, "type": "upload", "image_id": upload_id, "name": data["name"], "log": log,
                      "started": time.time(), "total": data["size"], "path": destination}
    return {"job": jid, "name": data["name"]}


def _move_in(src, dst):
    """A rename; across two filesystems (an upload staged before this release) a copy written to the disk, then renamed
    into place, then the staged file removed: never EXDEV, never a half file under the final name (D8)."""
    try:
        os.replace(src, dst)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    part = dst + ".twinax-copy"
    try:
        with open(src, "rb") as a, open(part, "wb") as b:
            shutil.copyfileobj(a, b, 16 * 1024 * 1024)
            b.flush()
            os.fsync(b.fileno())
        shutil.copystat(src, part)
        os.replace(part, dst)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(part)
        raise
    os.remove(src)


def finish_upload_worker(upload_id, replace):
    _, meta, data = _upload_meta(upload_id)
    _verify_upload(upload_id, data)
    destination = _upload_target(data)
    files = data["files"]
    backup = None
    stage = None
    placed = False
    keep = False        # a failed conversion leaves the uploaded originals in place so finish can be retried
    try:
        if data["kind"] == "docker":
            p = subprocess.run(DOCKER + ["load", "-i", _part_path(upload_id)], capture_output=True, text=True)
            if p.returncode:
                raise RuntimeError((p.stderr.strip() or p.stdout.strip())[-500:] or "docker load failed")
            note_got(*re.findall(r"^Loaded image: (\S+)", p.stdout, re.M))
        else:
            parent = os.path.dirname(destination)
            os.makedirs(parent, exist_ok=True)
            if data["kind"] == "qemu":
                for i, f in enumerate(files):          # taken as it is: never one that reads another file (BD3-18)
                    other = None if f["convert"] or f.get("ova") else outside_file(_part_path(upload_id, i))
                    if other:
                        raise RuntimeError(f"{f['filename']} is refused: it names another file to read ({other}); "
                                           "upload a disk image that stands alone")
                    why = "" if f["convert"] or f.get("ova") else damaged(_part_path(upload_id, i), f["filename"])
                    if why:
                        raise RuntimeError(f"{f['filename']} is refused: {why}")
                stage = os.path.join(parent, ".twinax-upload-" + upload_id)
                os.mkdir(stage)
                todo = [i for i, f in enumerate(files) if f["convert"]]
                keep = True
                infos = plan_conversions([_part_path(upload_id, i) for i in todo], stage)
                for n, (i, info) in enumerate(zip(todo, infos), 1):
                    print(f"converting file {n} of {len(todo)}: {files[i]['filename']}", flush=True)
                    convert_image(_part_path(upload_id, i), os.path.join(stage, os.path.basename(files[i]["destination"])), info["format"])
                for i in [i for i, f in enumerate(files) if f.get("ova")]:     # every disk of the appliance, read in place (L6g)
                    import l6g_vmdisk
                    try:
                        plan, machine = l6g_vmdisk.ova_plan(_part_path(upload_id, i), os.path.basename(files[i]["destination"]))
                    except l6g_vmdisk.Bad as e:
                        raise RuntimeError(str(e))
                    if l6g_vmdisk.describe(machine):
                        print(l6g_vmdisk.describe(machine), flush=True)
                    infos = plan_conversions([src for src, _, _ in plan], stage)
                    for n, ((src, _, name), info) in enumerate(zip(plan, infos), 1):
                        print(f"converting disk {n} of {len(plan)} of {files[i]['filename']}", flush=True)
                        convert_image(src, os.path.join(stage, name), info["format"])
                keep = False
                for i, f in enumerate(files):
                    if f.get("ova"):
                        continue                                   # its disks are in the stage already
                    if not f["convert"]:
                        _move_in(_part_path(upload_id, i), os.path.join(stage, os.path.basename(f["destination"])))
                source = stage
            else:
                source = os.path.join(parent, ".twinax-upload-" + upload_id)
                _move_in(_part_path(upload_id), source)
            if data["kind"] == "qemu":
                try:
                    core.image_free(os.path.basename(destination))     # asked again: a device was started while it was converted
                except Fail as e:
                    raise RuntimeError(e.msg)
            if _taken(destination):
                if not replace:
                    raise RuntimeError("image already exists")
                backup = destination + ".twinax-backup-" + upload_id
                os.replace(destination, backup)
            os.replace(source, destination)
            stage = None
            placed = True
        if backup:
            shutil.rmtree(backup) if os.path.isdir(backup) else os.remove(backup)
        print("Upload installed successfully", flush=True)
    except Exception as e:
        if placed and os.path.exists(destination):
            shutil.rmtree(destination) if os.path.isdir(destination) else os.remove(destination)
        if backup and os.path.exists(backup):
            os.replace(backup, destination)
        if stage and os.path.exists(stage):
            shutil.rmtree(stage, ignore_errors=True)
        if keep:
            data["finishing"], data["error"] = False, upload_error_text(e)
            durable.write(meta, json.dumps(data))
            raise
        _remove_upload_files(upload_id, data)
        raise
    _remove_upload_files(upload_id, data)


def upload_error_text(e):
    if isinstance(e, OSError) and e.errno == errno.ENOSPC:
        return "disk full"
    return str(getattr(e, "msg", None) or e)[-300:]


def run_upload_worker(upload_id, replace):
    """Entry point of the upload job process: one clear 'Failed: reason' line in the job log, non-zero exit."""
    try:
        finish_upload_worker(upload_id, replace)
    except Exception as e:
        print("Failed: " + upload_error_text(e), flush=True)
        sys.exit(1)


def upload_start(c):
    core.need_admin(c.user)
    return create_upload(c.body)


def upload_chunk(c):
    core.need_admin(c.user)
    try:
        offset, index = int(c.q.get("offset", "-1")), int(c.q.get("file", "0"))
    except ValueError:
        raise Fail(400, "offset and file must be integers")
    return write_upload_chunk(c.q.get("id", ""), offset, c.body, index)


def upload_cancel(c):
    core.need_admin(c.user)
    return cancel_upload(str(c.body.get("id", "")))


def upload_routes():
    EXTRA_ROUTES[("POST", "/store/upload/start")] = upload_start
    EXTRA_ROUTES[("PUT", "/store/upload/chunk")] = upload_chunk
    EXTRA_ROUTES[("GET", "/store/upload/status")] = lambda c: (core.need_admin(c.user), upload_status(c.q.get("id", "")))[1]
    EXTRA_ROUTES[("POST", "/store/upload/finish")] = finish_upload
    EXTRA_ROUTES[("POST", "/store/upload/cancel")] = upload_cancel


upload_routes()
sweep_uploads()


def docker_pull(c):
    core.need_admin(c.user)
    image = re.sub(r"^(docker\.io/)?(library/)?", "", str(c.body.get("image", "")))     # the store lists it without: one name for one image
    if image not in {i for i, _, _ in CONTAINERS} and not re.fullmatch(r"([a-z0-9][a-z0-9.-]*(:[0-9]{1,5})?/)?[a-z0-9][a-z0-9._/-]{0,120}(:[A-Za-z0-9._-]{1,60})?", image):
        raise Fail(400, "not a valid image name")
    if any(j["image_id"] == image and j["proc"].poll() is None for j in core.jobs.values()):
        raise Fail(409, "already downloading")
    jid = f"{int(time.time())}-docker-{re.sub(r'[^A-Za-z0-9]', '_', image)}"
    log = f"{core.DATA}/pull-{jid}.log"
    proc = core.subprocess.Popen(DOCKER + ["pull", image], stdout=open(log, "a"), stderr=core.subprocess.STDOUT)
    core.jobs[jid] = {"proc": proc, "type": "docker", "image_id": image, "name": image, "log": log, "started": time.time(), "total": 0, "path": None}
    note_got(image)
    return {"job": jid, "name": image}


def docker_remove(c):
    core.need_admin(c.user)
    image = str(c.body.get("image", ""))
    if image not in {i for i, _, _ in CONTAINERS} and not is_lab_image(image, lab_docker_images() | got_here()):
        raise Fail(403, "This image was not installed through twinax and no lab uses it, so twinax does not remove it.")
    keep = sorted(i for i in lab_docker_images() if "@sha256:" in i)          # a device may use it by its digest (final audit, second reader)
    p = core.subprocess.run(DOCKER + ["rmi", image] + (["--keep", *keep] if keep else []), capture_output=True, text=True)
    if p.returncode:
        raise Fail(409, "cannot remove: " + ((p.stderr or "").strip()[-200:] or "in use"))
    note_got(image, gone=True)
    import ctrimage
    ctrimage.forget(os.path.join(core.DATA, "engine", "ctr"), image)                             # its unpacked copy, larger than the image itself (final audit B-27)
    docker_present(fresh=True)
    return {"removed": image}


def docker_search(c):
    """Docker Hub search: name, description, stars, official. Most popular first."""
    q = str(c.q.get("q", "")).strip()
    host = q.split("/", 1)[0] if "/" in q else ""
    if ("." in host or ":" in host or host == "localhost") and re.fullmatch(r"[a-z0-9][a-z0-9._/:-]{0,180}(:[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?", q):
        return [{"name": q, "description": f"From {host}", "stars": 0, "official": False, "registry": host}]
    if not re.fullmatch(r"[A-Za-z0-9._/ -]{1,60}", q):
        raise Fail(400, "search for a name, e.g. netshoot")
    p = core.subprocess.run(DOCKER + ["search", "--limit", "24", "--format", "{{json .}}", q], capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        raise Fail(502, "Docker Hub did not answer: " + (p.stderr.strip()[-150:] or "no internet?"))
    out = []
    for l in p.stdout.splitlines():
        try:
            d = json.loads(l)
        except ValueError:
            continue
        out.append({"name": d.get("Name"), "description": (d.get("Description") or "")[:160], "stars": int(d.get("StarCount") or 0),
                    "official": str(d.get("IsOfficial")).lower() in ("true", "[ok]", "ok")})
    return sorted(out, key=lambda x: (-x["official"], -x["stars"]))


def registry_logins(c):
    """The registries this server signs in to, by host and user (never the password): Images > Add > Registry sign-ins."""
    core.need_admin(c.user)
    import registry
    return {"logins": registry.logins_shown()}


def registry_login(c):
    """Keep, replace or (forget: true) drop the sign-in a registry's pulls use (audit 12-13, BD3-05)."""
    core.need_admin(c.user)
    import registry
    b = c.body
    try:
        host = registry.set_login(b.get("host"), b.get("user"), None if b.get("forget") is True else b.get("password"))
    except registry.RegistryError as e:
        raise Fail(400, str(e))
    return {"host": host, "logins": registry.logins_shown()}


EXTRA_ROUTES[("GET", "/store/registry/logins")] = registry_logins
EXTRA_ROUTES[("POST", "/store/registry/login")] = registry_login
EXTRA_ROUTES[("GET", "/store/docker/search")] = docker_search
EXTRA_ROUTES[("POST", "/store/docker/pull")] = docker_pull
EXTRA_ROUTES[("POST", "/store/docker/remove")] = docker_remove


# ---------------------------------------------------------------- custom node templates (the admin's own definitions)
# kept in CUSTOM_DIR as <name>.yaml in devdefs' format (kind, display, defaults): twinax's own folder, on every server;
# the legacy template folders are never written (full review 12-06, D3)
TPL_NAME = re.compile(r"[a-z][a-z0-9]{1,30}")


def custom_list():
    out = []
    for f in sorted(glob.glob(os.path.join(CUSTOM_DIR, "*.yaml"))):
        name = os.path.basename(f)[:-5]
        d = _custom_doc(name)
        if d is not None:
            out.append({"name": name, "listname": str((d.get("display") or {}).get("description") or name)[:80]})
    return out


def ready_made(name):
    """A device twinax brings under this name with no definition of its own (a container router, a device of several
    machines, a switch): a type of the admin's own would take its place in the list, and its files (Duet D-117)."""
    import devtypes, l6d_multivm, l6f_switches
    shipped = os.path.join(devtypes.SHIPPED, name + ".json")
    return name in l6d_multivm.BUNDLES or name in l6f_switches.TYPES or os.path.exists(shipped)


def _write_custom(name, doc, new=False):
    from labyaml.yamlsub import dumps, YamlError
    try:
        text = dumps(doc)
    except YamlError as e:                    # a float, a list of lists ... PyYAML read: said with the key (review D10c)
        bad = [k for k, v in (doc.get("defaults") or {}).items() if not _writable(v, dumps)]
        raise Fail(400, f"the template cannot be kept: {e}" + (f" (in {', '.join(bad)})" if bad else ""))
    os.makedirs(CUSTOM_DIR, exist_ok=True)
    path = os.path.join(CUSTOM_DIR, name + ".yaml")
    # a temporary file of its own (two writers shared one name and wrote into each other's), and a new template is
    # published only under a free name, the check and the taking as one step (Codex part 3, D22; onewriter)
    fd, tmp = tempfile.mkstemp(dir=CUSTOM_DIR, prefix=f".{name}.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    import onewriter
    try:
        onewriter.publish(tmp, path, new=new)
    except FileExistsError:
        raise Fail(409, "a device type with that name is here already")
    _cache.pop("tpl", None)


def _writable(v, dumps):
    try:
        dumps({"k": v})
        return True
    except ValueError:
        return False


def _base_doc(base):
    """A definition to start a custom one from, in devdefs' format: the admin's own, else the built-in one."""
    own = d = _custom_doc(base)
    try:
        import devdefs
        base = next((n for n in devdefs.names() if n.lower() == base), base)      # 128T is listed as 128t
        d = devdefs._read(base) if own is None else devdefs.with_methods(base, own)
    except (ImportError, ValueError, KeyError, TypeError):
        d = own
    if isinstance(d, dict):
        return json.loads(json.dumps(d))
    return None


def templates_get(c):
    core.need_admin(c.user)
    if c.q.get("base"):                                  # the values a new one starts from, shown beside its fields
        y = _base_doc(c.q["base"]) if c.q["base"] in templates() else None
        if y is None:
            raise Fail(404, "that device type is not here any more: choose another to start from")
        import eveapi
        kinds = y.get("variants") or {}                  # what this server's processor changes in it
        mine = kinds.get("amd" if eveapi.default().cpu_vendor() == "AuthenticAMD" else "intel") or {}
        return {k: mine.get(k, (y.get("defaults") or {}).get(k)) for k in ("cpu", "ram", "ethernet", "console")}
    custom = {t["name"] for t in custom_list()}
    base = sorted(({"name": k, "description": v["product"], "type": v["type"], "custom": k in custom} for k, v in templates().items()), key=lambda x: x["description"].lower())
    return {"templates": base, "custom": custom_list()}


def _vm_type_only(doc, name=None):
    """Only a virtual machine's type can be made into one of your own: the others are known by their built-in names, so one
    of another name was never listed, or never started (final audit; Duet D-103)."""
    if doc.get("kind") == "docker":
        raise Fail(400, "a container needs no device type of its own: add the Docker device and choose the image in it")
    if doc.get("kind") != "qemu" and name not in templates():
        raise Fail(400, "only a virtual machine can be a device type of your own: for IOL, Dynamips and the PC simulator, add the image to the type twinax lab has")


def templates_add(c):
    core.need_admin(c.user)
    b = c.body
    name, base = str(b.get("name", "")), str(b.get("base", ""))
    if not TPL_NAME.fullmatch(name):
        raise Fail(400, "name: lower-case letters and digits, starting with a letter (it becomes the image folder prefix)")
    if name in templates() or ready_made(name):
        raise Fail(409, "a device type with that name is here already")
    y = _base_doc(base) if base in templates() else None
    if y is None:
        raise Fail(404, "that device type is not here any more: choose another to start from")
    _vm_type_only(y)
    disp, dflt = y.setdefault("display", {}), y.setdefault("defaults", {})
    disp["description"] = str(b.get("description") or disp.get("description") or name)[:80]
    disp["name"] = str(b.get("prefix") or name)[:20]
    dflt.setdefault("based_on", base)                    # its ports are named, and its commands known, like the base's (Duet D-104)
    for k in ("cpu", "ram", "ethernet"):
        if str(b.get(k) or "").isdigit():
            dflt[k] = int(b[k])
    from eveapi.labdoc import PLAIN_CONSOLES
    if b.get("console") in PLAIN_CONSOLES:
        dflt["console"] = b["console"]
    if b.get("icon"):
        disp["icon"] = os.path.basename(str(b["icon"]))
    if b.get("qemu_options"):
        dflt["qemu_options"] = str(b["qemu_options"])[:500]
    for v in (y.get("variants") or {}).values():         # what the admin chose holds on every processor
        for k in ("cpu", "ram", "ethernet", "console", "qemu_options"):
            if b.get(k) and k in v and dflt.get(k) is not None:
                del v[k]
    _write_custom(name, y, new=True)
    os.makedirs(os.path.join(imagepaths.IMAGES_ROOT, "qemu"), exist_ok=True)
    return {"name": name, "image_folder": _template_folder(name)}


def templates_delete(c):
    core.need_admin(c.user)
    name = str(c.body.get("name", ""))
    if name not in {t["name"] for t in custom_list()}:
        raise Fail(404, "only a device type you made can be deleted")
    os.remove(os.path.join(CUSTOM_DIR, name + ".yaml"))
    _cache.pop("tpl", None)
    return {"deleted": name}


EXTRA_ROUTES[("GET", "/admin/templates")] = templates_get
EXTRA_ROUTES[("POST", "/admin/templates")] = templates_add
EXTRA_ROUTES[("POST", "/admin/templates/delete")] = templates_delete


# ---------------------------------------------------------------- template YAML import
TEMPLATE_TYPES = ("qemu", "iol", "dynamips", "docker")
TEMPLATE_MAX = 64 * 1024


def validate_template_yaml(text):
    """Parse an uploaded template (the template shape: type, name, description and the run fields) and check the
    keys the custom-template code reads."""
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > TEMPLATE_MAX:
        raise Fail(400, "send the template text, at most 64 KB")
    try:
        y = _yaml_load(text)
    except Exception as e:
        raise Fail(400, "not valid YAML: " + (str(e).splitlines() or [""])[0][:160])
    if not isinstance(y, dict):
        raise Fail(400, "a template must be a YAML mapping")
    return check_template(y)


def check_template(y, types=TEMPLATE_TYPES):
    missing = [k for k in ("type", "name", "description") if not str(y.get(k) or "").strip()]
    if missing:
        raise Fail(400, "template is missing: " + ", ".join(missing))
    if y["type"] not in types:
        raise Fail(400, "type must be one of " + ", ".join(types))
    if y["type"] == "qemu":
        for k in ("cpu", "ram", "ethernet"):
            v = y.get(k)
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise Fail(400, f"{k} must be a positive number for a QEMU template")
    from eveapi.labdoc import PLAIN_CONSOLES
    if y.get("console") is not None and y.get("console") not in PLAIN_CONSOLES:
        raise Fail(400, f"console must be {', '.join(PLAIN_CONSOLES[:-1])} or {PLAIN_CONSOLES[-1]}")
    # the interface names are text: a number or a nested list stopped every device of that type (audit 12-13, D1-11)
    names = y.get("eth_name")
    if names is not None and not (isinstance(names, str) or isinstance(names, list)
                                  and all(isinstance(n, (str, int)) and not isinstance(n, bool) for n in names)):
        raise Fail(400, "eth_name must be a name or a list of names")
    if y.get("eth_format") is not None and not isinstance(y["eth_format"], str):
        raise Fail(400, "eth_format must be text, such as Gi0/{0}")
    return y


def type_doc(text):
    """A device type file's text -> the definition twinax keeps: twinax's own format (what templates_file gives) or a template."""
    import devdefs
    try:
        y = _yaml_load(text) if isinstance(text, str) and len(text.encode()) <= TEMPLATE_MAX else None
    except Exception:
        y = None                                         # validate_template_yaml says why
    if not (isinstance(y, dict) and "kind" in y and "type" not in y):
        return devdefs.doc_of_template(validate_template_yaml(text))
    try:
        devdefs.check(y)
    except ValueError as e:
        raise Fail(400, f"this device type file cannot be used: {e}")
    for one in (y.get("variants") or {"": {}}).values():      # the values of each CPU maker: some are said only there
        check_template({**y["defaults"], **one, **y["display"], "type": y["kind"]}, (*TEMPLATE_TYPES, "vpcs"))
    return y


def templates_file(c):
    """GET ?name= -> {"name", "text"}: a device type of your own as a file another server imports (A5)."""
    core.need_admin(c.user)
    name = str(c.q.get("name", ""))
    if _custom_doc(name) is None:
        raise Fail(404, "only a device type you made can be exported")
    from labyaml.yamlsub import dumps
    # with its family's ways to give and read a config: kept under a built-in's name they come by that name, which the file leaves behind
    return {"name": name + ".yaml", "text": dumps(_base_doc(name))}


def templates_import(c):
    core.need_admin(c.user)
    b = c.body
    name = str(b.get("name", ""))
    if not TPL_NAME.fullmatch(name):
        raise Fail(400, "name: lower-case letters and digits, starting with a letter (it becomes the image folder prefix)")
    doc = type_doc(b.get("yaml"))
    _vm_type_only(doc, name)
    custom = {t["name"] for t in custom_list()}
    exists = name in templates()
    if not exists and ready_made(name):
        raise Fail(409, f"{name} is the name of a device twinax brings: give the type another name")
    if exists and not b.get("replace"):
        kind = "one of your custom templates" if name in custom else "a built-in template"
        raise Fail(409, f"{name} is already {kind}; confirm replace to overwrite it")
    # a built-in one replaced is shadowed by this file only: twinax's own definition stays as it shipped
    # not confirmed as a replace: a new one, which never takes the place of one made meanwhile (D22)
    _write_custom(name, doc, new=not (exists and b.get("replace")) and name not in custom)
    return {"name": name, "replaced": exists, "image_folder": _template_folder(name)}


def _template_folder(name):
    """Where a template's images go: twinax's own image folder."""
    return os.path.join(imagepaths.IMAGES_ROOT, "qemu", f"{name}-<version>") + "/"


EXTRA_ROUTES[("POST", "/admin/templates/import")] = templates_import
EXTRA_ROUTES[("GET", "/admin/templates/file")] = templates_file


# ---------------------------------------------------------------- icon upload (twinax-owned storage)
ICON_MAX = 512 * 1024
ICON_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,60}\.(png|svg)")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def icon_dir():
    return os.path.join(core.DATA, "icons")


def validate_icon(name, data):
    """Returns the content type; raises Fail for a bad name, size, magic bytes or an unsafe SVG."""
    if not isinstance(name, str) or not ICON_NAME.fullmatch(name):
        raise Fail(400, "icon name: letters, digits, dash or underscore, ending in .png or .svg")
    if not data or len(data) > ICON_MAX:
        raise Fail(400, "icon must be 1 byte to 512 KB")
    if name.endswith(".png"):
        if not data.startswith(PNG_MAGIC):
            raise Fail(400, "that file is not a PNG image")
        return "image/png"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Fail(400, "SVG must be UTF-8 text")
    low = text.lower()
    if "<svg" not in low:
        raise Fail(400, "that file is not an SVG image")
    if "<script" in low or re.search(r"[\s\"'/]on[a-z]+\s*=", low) or "javascript:" in low or "<foreignobject" in low:
        raise Fail(400, "SVG contains scripts or event handlers and was refused")
    return "image/svg+xml"


def icon_upload(c):
    core.need_admin(c.user)
    import base64, binascii
    name = c.body.get("name")
    try:
        data = base64.b64decode(str(c.body.get("data", "")), validate=True)
    except (binascii.Error, ValueError):
        raise Fail(400, "icon data must be base64")
    validate_icon(name, data)
    os.makedirs(icon_dir(), exist_ok=True)
    path = os.path.join(icon_dir(), name)
    if os.path.exists(path) and not c.body.get("replace"):
        raise Fail(409, "an icon with that name exists; confirm replace to overwrite it")
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)
    return {"name": name, "url": "/store/icon?name=" + name}


def icon_list(c):
    try:
        names = sorted(n for n in os.listdir(icon_dir()) if ICON_NAME.fullmatch(n))
    except OSError:
        names = []
    return [{"name": n, "url": "/store/icon?name=" + n} for n in names]


def icon_get(c):
    name = c.q.get("name", "")
    if not ICON_NAME.fullmatch(name):
        raise Fail(404, "no such icon")
    try:
        with open(os.path.join(icon_dir(), name), "rb") as f:
            data = f.read(ICON_MAX + 1)
    except OSError:
        raise Fail(404, "no such icon")
    c.handler.reply(200, raw=data, ctype=validate_icon(name, data),
                    extra={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})
    return core.SENT


def icon_delete(c):
    core.need_admin(c.user)
    name = str(c.body.get("name", ""))
    if not ICON_NAME.fullmatch(name):
        raise Fail(400, "not an icon name")
    try:
        os.remove(os.path.join(icon_dir(), name))
    except FileNotFoundError:
        raise Fail(404, "no such icon")
    return {"deleted": name}


# ---------------------------------------------------------------- icon packs (user 2026-12-01; names cleaned: iconpacks.py)
def pack_upload(c):
    """{pack, files: [{name, data (base64)}]}: one file or many into a pack; each name is cleaned, a bad file is skipped
    with its reason and the rest are saved."""
    core.need_admin(c.user)
    import base64, binascii, iconpacks
    try:
        pack = iconpacks.clean_pack(c.body.get("pack"))
    except ValueError as e:
        raise Fail(400, str(e))
    files = c.body.get("files") or []
    if not isinstance(files, list) or not files:
        raise Fail(400, "no files")
    d = os.path.join(icon_dir(), pack)
    have = set(os.listdir(d)) if os.path.isdir(d) else set()
    if len(have) + len(files) > iconpacks.MAX_FILES:
        raise Fail(400, f"a pack holds at most {iconpacks.MAX_FILES} icons")
    raw = []
    for f in files:
        try:
            raw.append((str(f.get("name", "")), base64.b64decode(str(f.get("data", "")), validate=True)))
        except (binascii.Error, ValueError, AttributeError):
            raw.append((str(f.get("name", "")) if isinstance(f, dict) else "?", None))
    todo, skipped = iconpacks.plan([(n, b) for n, b in raw if b is not None], existing=have)
    skipped += [(n, "not base64") for n, b in raw if b is None]
    saved = []
    os.makedirs(d, exist_ok=True)
    for name, data in todo:
        try:
            validate_icon(name, data)
        except Fail as e:
            skipped.append((name, e.msg))
            continue
        path = os.path.join(d, name)
        with open(path + ".tmp", "wb") as fh:
            fh.write(data)
        os.replace(path + ".tmp", path)
        saved.append(name)
    return {"pack": pack, "saved": saved, "skipped": [{"name": n, "why": w} for n, w in skipped]}


def pack_list(c):
    out = []
    try:
        for pack in sorted(os.listdir(icon_dir())):
            d = os.path.join(icon_dir(), pack)
            if os.path.isdir(d):
                icons = sorted(n for n in os.listdir(d) if ICON_NAME.fullmatch(n))
                out.append({"pack": pack, "icons": icons, "base": f"/images/icons/uploaded/{pack}/"})
    except OSError:
        pass
    return out


def pack_delete(c):
    core.need_admin(c.user)
    import iconpacks
    try:
        pack = iconpacks.clean_pack(c.body.get("pack"))
    except ValueError as e:
        raise Fail(400, str(e))
    d = os.path.join(icon_dir(), pack)
    if not os.path.isdir(d):
        raise Fail(404, "no such icon pack")
    shutil.rmtree(d)
    return {"deleted": pack}


EXTRA_ROUTES[("POST", "/store/pack")] = pack_upload
EXTRA_ROUTES[("GET", "/store/packs")] = pack_list
EXTRA_ROUTES[("POST", "/store/pack/delete")] = pack_delete
EXTRA_ROUTES[("POST", "/store/icon")] = icon_upload
EXTRA_ROUTES[("GET", "/store/icons")] = icon_list
EXTRA_ROUTES[("GET", "/store/icon")] = icon_get
EXTRA_ROUTES[("POST", "/store/icon/delete")] = icon_delete


# ---------------------------------------------------------------- lab archives (import)
IMPORT_CAP = 200 << 20      # uploaded bytes, and the total size of everything an archive would unpack to


def safe_member_name(name):
    """False for absolute paths, drive letters, `..` parts and NUL bytes (zip slip)."""
    n = str(name).replace("\\", "/")
    return bool(n) and "\0" not in n and not n.startswith("/") and not re.match(r"^[A-Za-z]:", n) and ".." not in n.split("/")


TAR_HEADERS = 64 << 20              # what an archive may hold beside its files


def _unpacked(data, most):
    """The plain bytes of a gzip, bzip2 or xz file; None when it is none of them (or broken)."""
    import bz2, gzip, lzma
    kind = next((m for magic, m in ((b"\x1f\x8b", gzip), (b"BZh", bz2), (b"\xfd7zXZ\0", lzma)) if data.startswith(magic)), None)
    if not kind:
        return None
    try:
        with kind.open(io.BytesIO(data)) as f:
            out = f.read(most + 1)
    except (OSError, EOFError, ValueError, lzma.LZMAError, zlib.error):
        return None
    if len(out) > most:
        raise Fail(413, "the archive would unpack to more than 200 MB")
    return out


def extract_labs(data, cap=IMPORT_CAP, folders=False):
    """[(file name, bytes)] of every lab file inside a zip / tar(.gz) archive, or the file itself when it is a plain one.
    folders: the name keeps its folders in the archive, "CCNP/r1.unl".
    Nothing is written to disk here; other members are ignored. An unsafe member name rejects the whole archive."""
    if len(data) > cap:
        raise Fail(413, "the file is larger than 200 MB")
    found, total = [], 0

    def take(name, size, read):
        nonlocal total
        if not safe_member_name(name):
            raise Fail(400, f"unsafe path in the archive: {name}")
        total += size
        if total > cap:
            raise Fail(413, "the archive would unpack to more than 200 MB")
        parts = name.replace("\\", "/").split("/")
        if "__MACOSX" in parts or parts[-1].startswith("._"):     # a Mac's own notes beside each file ("__MACOSX/CCNP/._r1.unl")
            return
        if labpath.names_lab(name.lower()):
            data = read()
            if not (name.lower().endswith(labpath.END) and labpath.foreign_text(data[:65536])):      # another program's YAML
                path = name.replace("\\", "/")
                found.append((posixpath.normpath(path) if folders else os.path.basename(path), data))

    broken = Fail(400, "this archive is damaged or locked with a password")
    if data[:4] == b"PK\x03\x04" and not zipfile.is_zipfile(io.BytesIO(data)):       # cut short: its list is at its end
        raise broken

    def whole(read):
        """read(), a file that cannot be read said as the archive's fault, not the server's (final audit, Duet B-614)."""
        def go():
            try:
                return read()
            except (zipfile.BadZipFile, tarfile.TarError, RuntimeError, NotImplementedError, EOFError, zlib.error, lzma.LZMAError, OSError):
                raise broken
        return go

    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for i in z.infolist():
                if i.is_dir():
                    continue
                take(i.filename, i.file_size, whole(lambda i=i: z.open(i).read(i.file_size + 1)[:i.file_size]))
    else:
        # unpacked first, up to the limit: reading a .tar.gz's list of files alone can fill the memory (final audit B-17)
        packed, data = data, _unpacked(data, cap + TAR_HEADERS)
        if data is None:
            if packed.startswith((b"\x1f\x8b", b"BZh", b"\xfd7zXZ\0")):
                raise broken
            data = packed
        try:
            t = tarfile.open(fileobj=io.BytesIO(data), mode="r:")
        except tarfile.TarError:
            t = None
        if t is None:
            return [("lab", data)]
        with t:
            for m in whole(t.getmembers)():
                if m.isfile():                 # links, devices and folders are skipped
                    take(m.name, m.size, whole(lambda m=m: t.extractfile(m).read()))
    if not found:
        raise Fail(400, "the archive contains no lab file (.yaml or .unl)")
    return found


# ---------------------------------------------------------------- missing images of the open lab
def lab_images(nodes, addons, docker_set, root=None):
    """One row per distinct (type, image) used by the lab's nodes, with whether it is installed on this server: in twinax's
    image folder (`root`, default imagepaths.IMAGES_ROOT) or in the legacy folder (`addons`) while it is there."""
    rows = {}
    for n in nodes.values():
        kind, image = n.get("type"), n.get("image")
        if kind not in ("qemu", "iol", "dynamips", "docker") or not image or not safe_member_name(image):
            continue
        r = rows.setdefault((kind, image), {"type": kind, "image": image, "template": n.get("template") or "", "nodes": []})
        r["nodes"].append(n.get("name") or "")
    folders = imagepaths.roots(root, addons)
    for (kind, image), r in rows.items():
        if kind == "qemu":
            r["installed"] = any(imagepaths.holds_disks(os.path.join(f, "qemu", image)) for f in folders)
        elif kind in ("iol", "dynamips"):
            try:
                imagepaths.path_of(kind, "bin", image, folders=folders)
                r["installed"] = True
            except (ValueError, OSError):
                r["installed"] = False
        else:
            r["installed"] = image in docker_set or (":" not in image and image + ":latest" in docker_set) or (image.endswith(":latest") and image[:-7] in docker_set)
    return sorted(rows.values(), key=lambda r: (r["installed"], r["type"], r["image"].lower()))


@functools.lru_cache(maxsize=1)                     # the types come with the release
def types_that_get():
    """{(node type, image): device type} of the images twinax's own types fetch or build: a lab downloaded from the site asked
    for an upload of the FRR image that one press in the device list gets (final audit, Duet F-202)."""
    import enginetypes
    out = {}
    for tid in enginetypes.STORE.ids():
        g = (enginetypes.STORE.get(tid) or {}).get("get") or {}
        if g.get("how") in ("pull", "build", "download") and g.get("image"):
            out.setdefault(("qemu" if g["how"] == "download" else "docker", g["image"]), tid)
    return out


def with_get(rows):
    for r in rows:
        tid = None if r["installed"] else types_that_get().get((r["type"], r["image"]))
        if tid:
            r["get"] = tid
    left = [r for r in rows if not r["installed"] and not r.get("get")]
    if left:                                           # the image lists of Settings may have it, with its address (Duet E-411)
        listed = {(e["type"], name) for _, e, name, _ in source_entries() if e["how"] != "vendor"}
        for r in left:
            r["listed"] = bool({(r["type"], r["image"]), (r["type"], r["image"] + ":latest")} & listed)
    return rows




def lab_images_view(user):
    nodes = core.lab_nodes(core.need_lab(user))
    rows = with_get(lab_images(nodes, core.ADDONS, docker_present()))
    for r in rows:
        r["available"] = False
    return {"images": rows, "missing": sum(1 for r in rows if not r["installed"])}




EXTRA_ROUTES[("GET", "/lab/images")] = lambda c: lab_images_view(c.user)

"""Independent device definitions in the template shape used by the builders."""
from copy import deepcopy
from pathlib import Path
import os
import re

from labyaml.yamlsub import loads as _yaml   # the project's own reader: no PyYAML on a master (full review A4)

DEVICES = Path(__file__).resolve().parent / "devices"
# the admin's own definitions (store.CUSTOM_DIR, written with labyaml's writer): read first, a file there wins over a
# built-in of the same name, so a custom template can be added to a lab and started (full review 12-06, D)
CUSTOM = Path(os.environ.get("TWINAX_CUSTOM_DEVICES", "/var/lib/twinax/data/devices"))   # core.DATA + /devices
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,80}\Z")


_SAID = set()


def _load(path):
    with path.open(encoding="utf-8") as source:
        data = _yaml(source.read())
    if not isinstance(data, dict):
        raise ValueError("not a mapping")
    return data


def check(data):
    """Raise ValueError with what is wrong when a definition of the admin's own cannot be used; its display texts become text."""
    if not isinstance(data.get("kind"), str) or not isinstance(data.get("display"), dict) or not isinstance(data.get("defaults"), dict):
        raise ValueError("it lacks kind, display or defaults")
    # every nested part the readers below take apart, not only the three above: `variants` written as a list passed
    # here, raised in get(), and took the whole device list down with it (audit 12-08, M73)
    variants = data.get("variants", {})
    if not isinstance(variants, dict) or any(not isinstance(v, dict) for v in variants.values()):
        raise ValueError("its variants is not a mapping of mappings")
    for key in ("apply", "export", "loader"):
        if key in data and not isinstance(data[key], dict):
            raise ValueError(f"its {key} is not a mapping")
    names = data["defaults"].get("eth_name")             # interface names: text, or a list of them (D1-11)
    if names is not None and not isinstance(names, (str, list)) or isinstance(names, list) and any(isinstance(n, (dict, list)) for n in names):
        raise ValueError("its eth_name is not a name or a list of names")
    if isinstance(data["defaults"].get("eth_format"), (dict, list)):
        raise ValueError("its eth_format is not text")
    # display texts are text: labyaml's writer keeps "1710" bare, which reads back as a number (12-13, D1-03)
    data["display"] = {k: v if isinstance(v, str) else str(v) for k, v in data["display"].items() if v is not None}


def _custom(name):
    """The admin's own definition of `name`, or None: none there, or one that cannot be used (unreadable, cut short, or
    without kind / display / defaults). A bad one is said once in the log and the built-in of that name is used: one bad
    file never empties the device list or breaks a type running labs use (review of the fixes 12-06, item 16)."""
    path = CUSTOM / (name + ".yaml")
    try:
        data = _load(path)
        check(data)
        return data
    except FileNotFoundError:
        return None
    except Exception as e:
        try:
            key = (str(path), path.stat().st_mtime_ns)
        except OSError:
            key = (str(path), None)
        if key not in _SAID:
            _SAID.add(key)
            print(f"devices: {path} is not used ({type(e).__name__}: {e}); the built-in definition of {name}, if any, is",
                  flush=True)
        return None


def based_on(name):
    """The built-in type that one of the admin's own was made from (`based_on`), else the name itself: what a family is
    known by, its ports' names and its commands, goes with it (Duet D-104)."""
    name = str(name or "")
    if not _NAME.fullmatch(name) or not (CUSTOM / (name + ".yaml")).exists():
        return name
    return str(((_custom(name) or {}).get("defaults") or {}).get("based_on") or name)


def names():
    built = {p.stem for p in DEVICES.glob("*.yaml") if _NAME.fullmatch(p.stem)}
    own = {p.stem for p in CUSTOM.glob("*.yaml") if _NAME.fullmatch(p.stem) and p.stem not in built and _custom(p.stem)}
    return sorted(built | own)


def with_methods(name, data):
    """The admin's own definition `data` of `name`, with the built-in's `apply` and `export` where it says nothing of them:
    an old platform's template has no such part, and one moved in or imported under a built-in's name took that family's
    saved configs away (re-audit 12-14, D-N2). Never for another kind of device: those ways are not its own."""
    missing = [k for k in ("apply", "export", "loader") if k not in data]
    built = _built_in(name) if missing else None
    return {**data, **{k: deepcopy(built[k]) for k in missing if k in built}} if built and built.get("kind") == data.get("kind") else data


def _read(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        return None
    data = _custom(name)
    return with_methods(name, data) if data is not None else _built_in(name)


def _built_in(name):
    path = DEVICES / (name + ".yaml")
    try:
        return _load(path)
    except FileNotFoundError:
        return None
    except ValueError:
        raise ValueError(f"invalid device definition: {path}")


def get(name, cpu_vendor):
    data = _read(name)
    if data is None:
        return None
    fields = {"type": data["kind"], **data["display"], **data["defaults"]}
    variants = data.get("variants", {})
    vendor = "amd" if cpu_vendor == "AuthenticAMD" else "intel"
    fields.update(variants.get(vendor, variants.get("intel" if vendor == "amd" else "amd", {})))
    return {**deepcopy(fields), "options": {key: {"value": deepcopy(value)} for key, value in fields.items()}}


def _method(name, key):
    data = _read(name)
    if data is None:
        raise KeyError(name)
    method = data[key]
    if not isinstance(method, dict):
        raise ValueError(f"invalid {key} method for {name}")
    return deepcopy(method)


def loader_method(name):
    """What twinax types when the family's device stops at its boot loader (`loader`: prompt, list, file, boot), or None:
    a family without one, or none of that name. Never raises: a start never fails on it."""
    try:
        method = _read(name)
    except ValueError:
        return None
    method = (method or {}).get("loader")
    return deepcopy(method) if isinstance(method, dict) else None


DISPLAY = ("name", "description", "icon")


def doc_of_template(y):
    """An old platform's template (type, name, description, icon and its run fields) as a definition of the admin's own: the
    one form Images > Templates import and the move-in write (audit 12-13, D1-03)."""
    return {"kind": y["type"], "display": {k: str(y[k]) for k in DISPLAY if y.get(k) is not None},
            "defaults": {k: v for k, v in y.items() if k not in ("type", *DISPLAY)}}


def from_templates(texts):
    """{"intel"|"amd": an old platform's template text} (its two CPU folders) -> one definition: what both say is a default,
    what differs is that vendor's variant. Raises ValueError for a file that is not a template."""
    docs = {}
    for vendor, text in sorted(texts.items()):
        y = _yaml(text)
        if not isinstance(y, dict) or not isinstance(y.get("type"), str):
            raise ValueError(f"the {vendor} file is not a template (no type)")
        docs[vendor] = doc_of_template(y)
    first, *more = docs.values()
    if not more:
        return first
    flat = {v: {**d["display"], **d["defaults"]} for v, d in docs.items()}
    common = {k: x for k, x in flat[next(iter(flat))].items() if all(k in f and f[k] == x for f in flat.values())}
    return {"kind": first["kind"],
            "display": {k: x for k, x in first["display"].items() if k in common},
            "defaults": {k: x for k, x in common.items() if k not in DISPLAY},
            "variants": {v: {k: x for k, x in f.items() if k not in common} for v, f in flat.items()}}


def apply_method(name):
    return _method(name, "apply")


def export_method(name):
    return _method(name, "export")

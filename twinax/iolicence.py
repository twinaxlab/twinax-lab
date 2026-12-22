"""The user's IOL licence file on the master (iourc, beside the IOL images): one line per machine, `<hostname> = <key>;`
under [license]. twinax never makes a key: the admin types the 16-character key they hold for a machine, and twinax writes it
under that machine's own name, keeping every other line (user, 2026-11-30: nobody edits the file by hand). The members get
the file with the IOL image, fresh at every IOL start (agent images.ALWAYS_FRESH)."""
import os, re, threading

import imagepaths

KEY = re.compile(r"[0-9a-f]{16}")
HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
LINE = re.compile(r"^\s*([A-Za-z0-9._-]+)\s*=\s*[0-9a-fA-F]+\s*;?\s*$")
NO_KEY = "IOL has no licence key for "
_lock = threading.Lock()      # two saves at once: one read-modify-write after the other (one .part file)


def _read(path):
    """The file's text. Only a missing file is empty: any other read error is raised, never taken for "no keys" (a
    rewrite would then drop every other machine's line). Bytes that are not UTF-8 pass through unchanged."""
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def _path(path):
    """The file given, else the one imagepaths names (twinax's image folder; an existing EVE-NG one while only it has a licence, move-in)."""
    return path or imagepaths.licence_path()


def hosts(path=None):
    """The machines the file has a key line for (an unreadable file: none, so the Cluster page still lists machines)."""
    path = _path(path)
    try:
        return {m.group(1) for m in map(LINE.match, _read(path).splitlines()) if m}
    except OSError:
        return set()


def plain(reason, host):
    """A device's end in words to act on: IOL on a machine with no key line only prints the line it wants (cutover 12-10)."""
    return f'{NO_KEY}{host or "its machine"}: add it in Cluster, "IOL licence missing"' if "<16 char license>" in reason else reason


def set_key(host, key, path=None):
    """Write `host = key;` (replacing that host's line, if any). Raises ValueError with a sentence for a bad key or name."""
    path = _path(path)
    key = (key or "").strip().lower().rstrip(";")
    if not KEY.fullmatch(key):
        raise ValueError("an IOL licence key is 16 characters, 0-9 and a-f (for example 0123456789abcdef)")
    if not HOST.fullmatch(host or ""):
        raise ValueError(f"cannot write a licence line for the machine name {host!r}")
    with _lock:
        lines = [l for l in _read(path).splitlines() if not ((m := LINE.match(l)) and m.group(1) == host)]
        if not any(l.strip().lower() == "[license]" for l in lines):
            lines.insert(0, "[license]")
        at = next(i for i, l in enumerate(lines) if l.strip().lower() == "[license]") + 1
        while at < len(lines) and LINE.match(lines[at]):      # after the section's last key line
            at += 1
        lines.insert(at, f"{host} = {key};")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".part", "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write("\n".join(lines) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(path + ".part", 0o644)
        os.replace(path + ".part", path)                     # whole or not at all: an IOL start may read it now
    return host

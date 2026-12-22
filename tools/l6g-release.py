#!/usr/bin/env python3
"""Make and check twinax release files (the in-app update's input, twinax/l6g_update.py).

    l6g-release.py keygen KEYFILE                  a new Ed25519 key: the secret goes to KEYFILE (0600, keep it out of the
                                                   repository); the public key is printed for twinax/l6g_release_keys.py
    l6g-release.py build --key KEYFILE --version V --out FILE [--notes TEXT]
                         master:deb:FILE agent:deb:FILE[:AGENT_VERSION] ...
                                                   one release file: the packages, their manifest, its signature
    l6g-release.py sums --key KEYFILE FILE ...     SHA256SUMS of these files, beside them, with its signature and the public
                                                   key, for people who check a download by hand:
        openssl pkeyutl -verify -pubin -inkey twinax-release.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
    l6g-release.py verify FILE [--public HEX]      what the master checks before using a release

A package is ROLE:PKG:PATH[:VERSION] (role master|agent, packaging deb|rpm|tar; an agent package names its agent version,
which members compare with their own; read from the file name when left out: twinax-agent_<v>_all.deb).
"""
import argparse, base64, hashlib, io, json, os, re, sys, tarfile, time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "twinax"))
import l6g_sign, l6g_update


def keygen(path):
    secret = os.urandom(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(secret.hex() + "\n")
    print(l6g_sign.public_of(secret).hex())


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _anon(ti):
    """No builder's account name or ids inside a public release file."""
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = "root"
    ti.mode = 0o644
    return ti


def build(secret, version, out, packages, notes="", now=None):
    files = {}
    for spec in packages:
        parts = spec.split(":")
        if len(parts) < 3 or parts[0] not in ("master", "agent") or parts[1] not in ("deb", "rpm", "tar"):
            raise SystemExit(f"bad package {spec!r}: ROLE:PKG:PATH[:VERSION]")
        role, pkg, path = parts[:3]
        name = os.path.basename(path)
        if not l6g_update.NAME_OK.match(name) or name in files:
            raise SystemExit(f"bad or repeated package name {name!r}")
        meta = {"role": role, "pkg": pkg, "size": os.path.getsize(path), "sha256": _sha(path),
                "arch": "all" if re.search(r"_all\.|noarch", name) else (re.search(r"(x86_64|amd64|aarch64|arm64)", name) or [None, "all"])[1]}
        if role == "agent":
            m = re.search(r"[_-](\d+\.\d+\.\d+)", name)
            meta["version"] = parts[3] if len(parts) > 3 else (m.group(1) if m else None)
            if not meta["version"]:
                raise SystemExit(f"{name}: say its agent version (agent:{pkg}:{path}:VERSION)")
        files[name] = (path, meta)
    man = {"product": "twinax", "format": 1, "version": version, "date": time.strftime("%Y-%m-%d", time.gmtime(now)),
           "notes": notes, "files": {n: m for n, (_, m) in files.items()}}
    raw = json.dumps(man, indent=1, sort_keys=True).encode()
    sig = l6g_sign.sign(secret, raw)
    with tarfile.open(out, "w", format=tarfile.PAX_FORMAT) as tf:
        for name, data in (("manifest.json", raw), ("manifest.sig", sig.hex().encode())):
            ti = tarfile.TarInfo(name)
            ti.size, ti.mtime = len(data), int(now or time.time())
            tf.addfile(ti, io.BytesIO(data))
        for name, (path, _) in files.items():
            tf.add(path, arcname=name, filter=_anon)
    return man


def sums(secret, files):
    d = os.path.dirname(os.path.abspath(files[0]))
    if any(os.path.dirname(os.path.abspath(f)) != d for f in files):
        raise SystemExit("the files of one release are in one folder: SHA256SUMS names them without a path")
    raw = "".join(f"{_sha(f)}  {os.path.basename(f)}\n" for f in sorted(files)).encode()
    der = bytes.fromhex("302a300506032b6570032100") + l6g_sign.public_of(secret)          # RFC 8410: an Ed25519 public key
    pem = f"-----BEGIN PUBLIC KEY-----\n{base64.b64encode(der).decode()}\n-----END PUBLIC KEY-----\n".encode()
    for name, data in (("SHA256SUMS", raw), ("SHA256SUMS.sig", l6g_sign.sign(secret, raw)), ("twinax-release.pem", pem)):
        with open(os.path.join(d, name), "wb") as f:
            f.write(data)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen"); k.add_argument("keyfile")
    b = sub.add_parser("build"); b.add_argument("--key", required=True); b.add_argument("--version", required=True)
    b.add_argument("--out", required=True); b.add_argument("--notes", default=""); b.add_argument("packages", nargs="+")
    c = sub.add_parser("sums"); c.add_argument("--key", required=True); c.add_argument("files", nargs="+")
    v = sub.add_parser("verify"); v.add_argument("file"); v.add_argument("--public")
    a = ap.parse_args(argv)
    if a.cmd == "keygen":
        keygen(a.keyfile)
    elif a.cmd == "sums":
        with open(a.key) as f:
            sums(bytes.fromhex(f.read().strip()), a.files)
    elif a.cmd == "build":
        with open(a.key) as f:
            secret = bytes.fromhex(f.read().strip())
        man = build(secret, a.version, a.out, a.packages, a.notes)
        print(f"{a.out}: twinax {man['version']}, {len(man['files'])} packages, signed by {l6g_sign.public_of(secret).hex()}")
    else:
        trusted = [bytes.fromhex(a.public)] if a.public else None
        try:
            man = l6g_update.verify(a.file, trusted)
        except l6g_update.Bad as e:
            print(f"REFUSED: {e}")
            return 1
        print(f"OK: twinax {man['version']}: " + ", ".join(f"{n} ({m['role']}, {m['pkg']})" for n, m in man["files"].items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

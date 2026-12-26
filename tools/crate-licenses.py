#!/usr/bin/env python3
"""crate-licenses.py <out file>...: the licence texts of every Rust crate in twinax/native/console/Cargo.lock (what the
native helpers twinax-console, twinax-iol, twinax-units and twinax-term are built from), read from each crate's own files in the
local cargo registry. A crate without a licence file stops it (exit 1). Called by tools/build-native.sh; Apache-2.0 and
MIT both ask that the texts travel with the binaries (audit 12-04, group B: the cargo-about texts).
crate-licenses.py --desktop <cargo tree list> <out file>: the same for the desktop app (tools/build-desktop.sh)."""
import glob, os, re, sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LOCK = os.path.join(ROOT, "twinax", "native", "console", "Cargo.lock")
REG = os.path.join(os.environ.get("CARGO_HOME", os.path.expanduser("~/.cargo")), "registry", "src")
BUILD_ONLY = {"proc-macro2", "quote", "syn", "serde_derive", "unicode-ident"}    # run at build time, not inside the binaries
LICENCE = re.compile(r"^(licen[cs]e|copying|notice|unlicense)([-_.].*)?$", re.I)


def crates():
    text = open(LOCK, encoding="utf-8").read()
    out = []
    for block in text.split("[[package]]")[1:]:
        name = re.search(r'^name = "([^"]+)"', block, re.M).group(1)
        ver = re.search(r'^version = "([^"]+)"', block, re.M).group(1)
        if "source = " in block:                                  # our own crate has no registry source
            out.append((name, ver))
    return out


def main(outs):
    parts, heads, missing = [], [], []
    for name, ver in crates():
        dirs = glob.glob(os.path.join(REG, "*", f"{name}-{ver}"))
        if not dirs:
            missing.append(f"{name} {ver}: not in {REG} (run the build once)")
            continue
        d = dirs[0]
        lic = (re.search(r'^license\s*=\s*"([^"]+)"', open(os.path.join(d, "Cargo.toml"), encoding="utf-8").read(), re.M) or [None, "?"])[1]
        files = sorted(f for f in os.listdir(d) if LICENCE.match(f) and os.path.isfile(os.path.join(d, f)))
        if not files:
            missing.append(f"{name} {ver}: no licence file")
            continue
        heads.append(f"- {name} {ver} ({lic}){' - build time only' if name in BUILD_ONLY else ''}")
        parts.append("\n" + "-" * 78 + f"\n{name} {ver}: {lic}\n" + "-" * 78)
        for f in files:
            parts.append(f"[{f}]\n" + open(os.path.join(d, f), encoding="utf-8", errors="replace").read().strip() + "\n")
    if missing:
        print("crate licences missing:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 1
    text = ("twinax lab native helpers: third-party Rust crates\n\ntwinax-console, twinax-iol, twinax-units and twinax-term are built "
            "from twinax/native/console (Apache-2.0) with the crates below, each under its own licence, whose full text "
            "follows.\n\n" + "\n".join(heads) + "\n" + "\n".join(parts))
    for o in outs:
        os.makedirs(os.path.dirname(o), exist_ok=True)
        with open(o, "w", encoding="utf-8") as f:
            f.write(text)
        print(o)
    return 0


def desktop(tree, out):
    """The desktop app's crates, as `cargo tree --prefix none` lists what is inside it. A crate published without a licence
    file is named with its licence and where its source is."""
    parts, heads = [], []
    for name, ver in sorted({tuple(l.split()[:2]) for l in open(tree, encoding="utf-8") if len(l.split()) > 1 and "(/" not in l}):
        ver = ver.lstrip("v")
        d = glob.glob(os.path.join(REG, "*", f"{name}-{ver}"))[0]                 # built from it a moment ago
        toml = open(os.path.join(d, "Cargo.toml"), encoding="utf-8").read()
        lic, repo = ((re.search(rf'^{k}\s*=\s*"([^"]+)"', toml, re.M) or [None, ""])[1] for k in ("license", "repository"))
        src = f"https://crates.io/crates/{name}/{ver}"
        heads.append(f"- {name} {ver} ({lic or 'see its licence file'}), source: {src}")
        files = sorted(f for f in os.listdir(d) if LICENCE.match(f) and os.path.isfile(os.path.join(d, f)))
        parts.append("\n" + "-" * 78 + f"\n{name} {ver}: {lic}\n" + "-" * 78)
        parts += [f"[{f}]\n" + open(os.path.join(d, f), encoding="utf-8", errors="replace").read().strip() + "\n"
                  for f in files] or [f"No licence file in the crate; {repo or src}\n"]
    if len(heads) < 50:
        print(f"only {len(heads)} crates listed: not the desktop app's list", file=sys.stderr)
        return 1
    with open(out, "w", encoding="utf-8") as f:
        f.write("twinax lab desktop app: third-party Rust crates\n\nBuilt from twinax/desktop (Apache-2.0) with the crates below, "
                "unchanged, each under its own licence. The source of each is at the address beside it.\n\n"
                + "\n".join(heads) + "\n" + "\n".join(parts))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--desktop"]:
        sys.exit(desktop(*sys.argv[2:]))
    sys.exit(main(sys.argv[1:] or [os.path.join(ROOT, "twinax", "agent", "bin", "THIRD-PARTY-CRATES.txt"),
                                   os.path.join(ROOT, "twinax", "bin", "THIRD-PARTY-CRATES.txt")]))

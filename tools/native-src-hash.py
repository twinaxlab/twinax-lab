#!/usr/bin/env python3
"""native-src-hash.py [check <bin dir> <machine/name>...] : the sha256 of the source the native helpers (twinax-console,
twinax-iol, twinax-units, twinax-term) are built from: twinax/native/console's Cargo.toml, Cargo.lock and every file under src/,
each by its path in that folder and its bytes, in a fixed order (Cargo.toml, Cargo.lock, then src/ sorted by the path's
bytes): the same source gives the same value on any machine, whatever its folder, locale or file times.
tools/build-native.sh writes it as the fifth column of those helpers' rows in BUILD-MANIFEST.tsv; the package scripts run
"check", which refuses (exit 1, one sentence) when a named row has no hash, another than the source's of today, or is not
the row of the binary that lies there: a
package took an outdated recorder binary without a word (fault 37). One file for the writer and every checker, so the two
cannot drift."""
import hashlib, os, sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CRATE = os.path.join(ROOT, "twinax", "native", "console")


def src_hash():
    def stop(e):                                    # an unreadable folder under src/: never a hash of part of the source
        raise e
    found = []
    for d, _, fs in os.walk(os.path.join(CRATE, "src"), onerror=stop):
        found += [os.path.relpath(os.path.join(d, f), CRATE) for f in fs
                  if not f.startswith(".") and not f.endswith(("~", ".orig", ".rej"))]      # an editor's leftovers
    h = hashlib.sha256()
    for rel in ["Cargo.toml", "Cargo.lock"] + sorted(found, key=os.fsencode):
        with open(os.path.join(CRATE, rel), "rb") as f:
            h.update(os.fsencode(rel) + b"\0" + hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def check(bindir, names):
    where = os.path.relpath(bindir, ROOT)
    try:
        with open(os.path.join(bindir, "BUILD-MANIFEST.tsv"), encoding="utf-8") as f:
            rows = {c[0]: c for c in (l.split("\t") for l in f.read().splitlines()[1:])}
    except (OSError, UnicodeDecodeError):              # missing, unreadable, or not text
        return f"{where}/BUILD-MANIFEST.tsv cannot be read, so {names[0]} cannot be matched to its source: rebuild it with tools/build-native.sh"
    want = src_hash()
    for n in names:
        got = rows.get(n, [])[4:5]
        if not got or not got[0]:
            return f"{where}/{n} has no source hash in its BUILD-MANIFEST.tsv row, so it may be older than twinax/native/console: rebuild it with tools/build-native.sh"
        if got[0] != want:
            return f"{where}/{n} was built from another source than twinax/native/console holds now: rebuild it with tools/build-native.sh"
        try:
            with open(os.path.join(bindir, n), "rb") as f:
                is_it = hashlib.sha256(f.read()).hexdigest() == rows[n][1]
        except OSError:
            is_it = False
        if not is_it:                                  # an older one put back by hand under today's manifest
            return f"{where}/{n} is missing or not the binary its BUILD-MANIFEST.tsv row names: rebuild it with tools/build-native.sh"
    return None


def main(args):
    try:
        if not args:
            print(src_hash())
            return 0
        if args[0] == "check" and len(args) > 2:
            why = check(args[1], args[2:])
            if why:
                print(why, file=sys.stderr)
            return 1 if why else 0
    except OSError as e:
        print(f"the source in twinax/native/console could not be read ({e.strerror}: {e.filename}): its hash cannot be taken", file=sys.stderr)
        return 1
    print("usage: native-src-hash.py [check <bin dir> <machine/name>...]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

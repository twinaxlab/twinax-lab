#!/bin/sh
# Build twinax's native helpers as static binaries and put them where the agent packages take them from:
# twinax/agent/bin/x86_64/ (twinax runs on x86-64 machines only, owner 12-05: no other processor type is built).
# Reproducible and clean (audit CB-23, LG-22, CB-41, R-7): cargo builds with --locked (exactly the reviewed Cargo.lock), the
# Alpine builder is pinned by digest, the build paths are remapped so no home folder or login name lands in a binary (checked
# with strings after each build: the script fails otherwise), musl's copyright text goes beside the static binaries
# (MUSL-COPYRIGHT), and BUILD-MANIFEST.tsv in each bin folder records every binary's sha256, source and toolchain.
#   OUTROOT=<dir> puts the results under <dir>/twinax/... instead of the tree (a test build).
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUTROOT="${OUTROOT:-$ROOT}"
CARGO="$(command -v cargo || echo "$HOME/.cargo/bin/cargo")"
RUSTUP="$(command -v rustup || echo "$HOME/.cargo/bin/rustup")"
CH="${CARGO_HOME:-$HOME/.cargo}"; RH="${RUSTUP_HOME:-$HOME/.rustup}"
# panic and debug paths name /cargo, /rustup and /twinax instead of this machine's folders (the encoded form: folder names may
# hold spaces, which RUSTFLAGS would split)
US="$(printf '\037')"
export CARGO_ENCODED_RUSTFLAGS="--remap-path-prefix=$CH=/cargo$US--remap-path-prefix=$RH=/rustup$US--remap-path-prefix=$ROOT=/twinax"
unset RUSTFLAGS
ALPINE="docker.io/library/alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc"   # index digest, pinned 2026-12-04
MUSL_TEXT="$ROOT/tools/musl/COPYRIGHT-1.2.5"
LOGIN="$(id -un)"
clean() {   # a shipped binary must not name this machine's home folder or login
    if strings "$1" | grep -F -e "$HOME" -e "/$LOGIN/" -q; then echo "$1 still names $HOME or the login: not installed" >&2; rm -f "$1"; exit 1; fi
}
manifest() {   # <bin dir> <machine/name> <source> [<source sha256>] : one line per binary
    printf '%s\t%s\t%s\t%s%s\n' "$2" "$(sha256sum "$OUTROOT/$1/$2" | cut -c1-64)" "$3" "$TOOLCHAIN" "${4:+$(printf '\t')$4}" >> "$OUTROOT/$1/BUILD-MANIFEST.tsv.new"
}
for d in twinax/agent/bin twinax/bin; do install -d "$OUTROOT/$d"; printf 'binary\tsha256\tsource\ttoolchain\tsource sha256\n' > "$OUTROOT/$d/BUILD-MANIFEST.tsv.new"; done
# the helpers' source as this run reads it (tools/native-src-hash.py, also run by the package scripts: a binary older
# than its source is refused there, fault 37); only the rows built from it hold the fifth column
SRC=$(python3 "$ROOT/tools/native-src-hash.py")
LOCK=$(sha256sum "$ROOT/twinax/native/console/Cargo.lock" | cut -c1-16)
CRATE="twinax-console $(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/twinax/native/console/Cargo.toml" | head -1) (twinax/native/console, Cargo.lock sha256 $LOCK...)"
TOOLCHAIN="$("$CARGO" --version 2>/dev/null | cut -d' ' -f1-2), musl $(strings "$RH"/toolchains/*/lib/rustlib/x86_64-unknown-linux-musl/lib/self-contained/libc.a 2>/dev/null | grep -m1 -xE '1\.[0-9]+\.[0-9]+' || echo '?')"
for pair in x86_64:x86_64-unknown-linux-musl; do
    machine=${pair%%:*}; target=${pair##*:}
    "$RUSTUP" target list --installed 2>/dev/null | grep -qx "$target" || {      # never a silent skip (full review A8)
        echo "the Rust target $target is not installed: rustup target add $target" >&2; exit 1; }
    # twinax-console (the recorder), twinax-iol (the IOL runner), twinax-units (launcher.adopt) ship with the agent; twinax-term (the
    # browser terminal's bridge) runs beside the service on the master: twinax/bin/<machine>/
    for b in twinax-console twinax-iol twinax-units twinax-term; do
        dir=twinax/agent/bin; [ "$b" = twinax-term ] && dir=twinax/bin
        if (cd "$ROOT/twinax/native/console" && "$CARGO" build --release --locked --quiet --target "$target" --bin "$b"); then
            install -d "$OUTROOT/$dir/$machine"
            install -m 755 "$ROOT/twinax/native/console/target/$target/release/$b" "$OUTROOT/$dir/$machine/$b"
            clean "$OUTROOT/$dir/$machine/$b"
            manifest "$dir" "$machine/$b" "$CRATE, target $target" "$SRC"
            echo "$OUTROOT/$dir/$machine/$b"
        else echo "cargo build of $b for $target failed" >&2; exit 1
        fi
    done
done
for d in twinax/agent/bin twinax/bin; do install -m 644 "$MUSL_TEXT" "$OUTROOT/$d/MUSL-COPYRIGHT"; done
# the Rust crates' own licence texts, beside the binaries they are in (audit 12-04, group B)
python3 "$ROOT/tools/crate-licenses.py" "$OUTROOT/twinax/agent/bin/THIRD-PARTY-CRATES.txt" "$OUTROOT/twinax/bin/THIRD-PARTY-CRATES.txt" || exit 1
# VPCS 0.8.5 (BSD-2-Clause, Paul Meng; https://github.com/GNS3/vpcs at a pinned commit) with twinax's own patch
# (tools/vpcs/twinax-vpcs.patch: -N <name> as the console title, foreground under the service manager, never configures the
# host side of its tap; the same behaviour as EVE-NG's build, written here, no EVE-NG code). Static against musl, built in
# an Alpine container: it runs on any Linux, whatever its C library.
VPCS_COMMIT=4fbfd193eab0534c1aeddc69358635dd975f1380
ENGINE=$(command -v podman || command -v docker || true)
if [ -z "$ENGINE" ]; then                    # said, never skipped in silence; without a VPCS at all the build fails (A8)
    [ -f "$OUTROOT/twinax/agent/bin/x86_64/vpcs" ] || { echo "VPCS is not built and none is there: install podman or docker" >&2; exit 1; }
    echo "VPCS not rebuilt (no podman or docker here): the one in twinax/agent/bin/x86_64 stays" >&2
else
    W=$(mktemp -d)
    if git clone -q https://github.com/GNS3/vpcs.git "$W/src" && git -C "$W/src" checkout -q "$VPCS_COMMIT" && \
       (cd "$W/src" && patch -s -p1 < "$ROOT/tools/vpcs/twinax-vpcs.patch"); then
        for pair in x86_64:amd64; do
            machine=${pair%%:*}; arch=${pair##*:}
            rm -rf "$W/b" && cp -a "$W/src" "$W/b"
            if "$ENGINE" run --rm --arch "$arch" -v "$W/b:/b:Z" "$ALPINE" sh -c 'apk add -q build-base linux-headers >/dev/null &&
                   cd /b/src && make -s -f Makefile.linux CCOPT="-D_GNU_SOURCE -include sys/types.h -O2 -ffile-prefix-map=/b/src=." LDFLAGS="-static -s" >/dev/null 2>&1' \
               && [ -x "$W/b/src/vpcs" ]; then
                install -d "$OUTROOT/twinax/agent/bin/$machine"
                install -m 755 "$W/b/src/vpcs" "$OUTROOT/twinax/agent/bin/$machine/vpcs"
                clean "$OUTROOT/twinax/agent/bin/$machine/vpcs"
                manifest twinax/agent/bin "$machine/vpcs" "VPCS 0.8.5, github.com/GNS3/vpcs $VPCS_COMMIT + tools/vpcs/twinax-vpcs.patch"
                sed -i "\$s#\t[^\t]*\$#\t$ALPINE (build-base, musl)#" "$OUTROOT/twinax/agent/bin/BUILD-MANIFEST.tsv.new"
                echo "$OUTROOT/twinax/agent/bin/$machine/vpcs"
            else rm -rf "$W"; echo "the VPCS build for $machine failed" >&2; exit 1
            fi
        done
        install -m 644 "$W/src/COPYING" "$OUTROOT/twinax/agent/bin/VPCS-COPYING"
    else rm -rf "$W"; echo "the VPCS source could not be fetched or patched (github.com/GNS3/vpcs $VPCS_COMMIT)" >&2; exit 1
    fi
    rm -rf "$W"
fi
# the manifest lists what this run built; a binary it did not rebuild keeps its line from the last manifest
for d in twinax/agent/bin twinax/bin; do
    N="$OUTROOT/$d/BUILD-MANIFEST.tsv.new"; O="$OUTROOT/$d/BUILD-MANIFEST.tsv"
    if [ -f "$O" ]; then tail -n +2 "$O" | while IFS="$(printf '\t')" read -r b rest; do
        cut -f1 "$N" | grep -qx "$b" || { [ -f "$OUTROOT/$d/$b" ] && printf '%s\t%s\n' "$b" "$rest" >> "$N"; }; done; fi
    mv "$N" "$O"
done

#!/bin/sh
# Build twinax lab's own Dynamips (the emulator of the classic Cisco routers c1710, c3725, c7200) and its nvram_export
# tool, and put them where the agent packages take them from: twinax/agent/bin/<machine>/{dynamips,nvram_export}.
#
# Dynamips is GPL-2.0 (Christophe Fillot and the GNS3 team, https://github.com/GNS3/dynamips). twinax lab runs it as a
# separate program (agent/dynrun.py starts it in the device's unit): nothing of it is linked into twinax lab. What is
# shipped beside the binaries: its licence text (DYNAMIPS-COPYING), where the source is (DYNAMIPS-SOURCE.txt), and one
# line per binary in BUILD-MANIFEST.tsv. The complete corresponding source of exactly these binaries is written to
# dist/dynamips-<version>.sources/ (the upstream tree at the pinned commit as one archive, this script, the builder image).
#
# Static against musl, built in an Alpine container (the way VPCS is built, tools/build-native.sh): the binaries run on any
# Linux, whatever its C library. No libpcap (the "gen_eth" port type is not used: every port is a tap or a socket), so
# libelf is the only library in them. x86_64 only (twinax runs on x86-64 machines, owner 12-05), with Dynamips' own amd64
# recompiler (what every x86_64 installation has run for years).
#   OUTROOT=<dir> puts the results under <dir>/twinax/... and <dir>/dist/ instead of the tree (a test build).
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUTROOT="${OUTROOT:-$ROOT}"
VERSION=0.2.26
COMMIT=240add2841957240133df4dfc06f6a30eb1d36b6          # tag v0.2.26, 2026-11-30
REPO=https://github.com/GNS3/dynamips.git
ALPINE="docker.io/library/alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc"   # index digest, as tools/build-native.sh
MACHINES="${MACHINES:-x86_64}"
for machine in $MACHINES; do              # said before anything is fetched
    [ "$machine" = x86_64 ] || { echo "build-dynamips: no build for $machine: twinax runs on x86-64 (Intel or AMD) machines" >&2; exit 1; }
done
BIN=twinax/agent/bin
LOGIN="$(id -un)"
ENGINE=$(command -v podman || command -v docker || true)
[ -n "$ENGINE" ] || { echo "build-dynamips: podman or docker is needed (the build runs in an Alpine container)" >&2; exit 1; }

W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
git clone -q "$REPO" "$W/src"
git -C "$W/src" checkout -q "$COMMIT"
[ "$(git -C "$W/src" rev-parse HEAD)" = "$COMMIT" ] || { echo "build-dynamips: the source is not at $COMMIT" >&2; exit 1; }

clean() {   # a shipped binary must not name this machine's home folder or login
    if strings "$1" | grep -F -e "$HOME" -e "/$LOGIN/" -q; then echo "$1 still names $HOME or the login: not installed" >&2; rm -f "$1"; exit 1; fi
}
install -d "$OUTROOT/$BIN"
NEW="$OUTROOT/$BIN/BUILD-MANIFEST.tsv.dynamips"
: > "$NEW"
built=""
for machine in $MACHINES; do
    arch=amd64; code=amd64
    rm -rf "$W/b" && mkdir "$W/b" && git -C "$W/src" archive "$COMMIT" | tar -x -C "$W/b"
    # -ffile-prefix-map and no build date in the banner (__DATE__/__TIME__): the same source gives the same binary
    "$ENGINE" run --rm --arch "$arch" -v "$W/b:/b:Z" "$ALPINE" sh -c '
        set -e
        apk add -q build-base cmake linux-headers elfutils-dev libelf-static zlib-static zstd-static >/dev/null
        mkdir /b/build && cd /b/build
        cmake -Wno-dev -DCMAKE_BUILD_TYPE=Release -DDYNAMIPS_CODE=stable -DDYNAMIPS_ARCH='"$code"' \
              -DCMAKE_DISABLE_FIND_PACKAGE_PCAP=TRUE -DBUILD_UDP_SEND=OFF -DBUILD_UDP_RECV=OFF \
              -DCMAKE_FIND_LIBRARY_SUFFIXES=.a -DCMAKE_EXE_LINKER_FLAGS="-static -s" -DCMAKE_C_STANDARD_LIBRARIES="-lz -lzstd" \
              -DCMAKE_C_FLAGS="-D_GNU_SOURCE -ffile-prefix-map=/b=. -Wno-date-time -D__DATE__=\\\"twinax\\\" -D__TIME__=\\\"lab\\\" -Wno-builtin-macro-redefined" \
              .. >/b/cmake.log 2>&1 || { tail -40 /b/cmake.log >&2; exit 1; }
        make -j"$(nproc)" >/b/make.log 2>&1 || { tail -60 /b/make.log >&2; exit 1; }
        cp stable/dynamips stable/nvram_export /b/
        apk info -v musl elfutils-dev libelf-static zlib-static zstd-static 2>/dev/null | sort > /b/linked.txt
    '
    for b in dynamips nvram_export; do
        [ -x "$W/b/$b" ] || { echo "build-dynamips: $b was not built for $machine" >&2; exit 1; }
        install -d "$OUTROOT/$BIN/$machine"
        install -m 755 "$W/b/$b" "$OUTROOT/$BIN/$machine/$b"
        clean "$OUTROOT/$BIN/$machine/$b"
        printf '%s\t%s\t%s\t%s\n' "$machine/$b" "$(sha256sum "$OUTROOT/$BIN/$machine/$b" | cut -c1-64)" \
            "Dynamips $VERSION ($code), github.com/GNS3/dynamips $COMMIT, GPL-2.0, source in dist/dynamips-$VERSION.sources/" \
            "$ALPINE (linked: $(tr '\n' ' ' < "$W/b/linked.txt"))" >> "$NEW"      # each static library's version (A8)
        echo "$OUTROOT/$BIN/$machine/$b"
    done
    built="$built $machine"
done

# the licence text and where the source is, beside the binaries (GPL-2.0, section 3)
install -m 644 "$W/src/COPYING" "$OUTROOT/$BIN/DYNAMIPS-COPYING"
cat > "$OUTROOT/$BIN/DYNAMIPS-SOURCE.txt" <<EOF
dynamips and nvram_export in this folder are Dynamips $VERSION, the Cisco router emulator by Christophe Fillot and the
GNS3 team, licensed under the GNU General Public License version 2 (DYNAMIPS-COPYING). They are unmodified builds of
  $REPO at commit $COMMIT (tag v$VERSION)
made by tools/build-dynamips.sh of twinax lab. twinax lab runs them as separate programs; they are not part of it.
The complete corresponding source (that tree as one archive, the build script and the builder image's name) is in
dist/dynamips-$VERSION.sources/ of the twinax lab release these binaries came with, and is given to anyone who asks
the twinax lab project for it, for at least three years from the release.
EOF

# the complete corresponding source, kept with the release
S="$OUTROOT/dist/dynamips-$VERSION.sources"
install -d "$S"
git -C "$W/src" archive --format=tar.gz --prefix="dynamips-$VERSION/" -o "$S/dynamips-$VERSION-$(echo "$COMMIT" | cut -c1-12).tar.gz" "$COMMIT"
install -m 644 "$0" "$S/build-dynamips.sh"
printf 'source: %s commit %s (tag v%s)\nbuilder image: %s\npackages: build-base cmake linux-headers elfutils-dev libelf-static zlib-static zstd-static\nlinked: %s\nbuilt:%s\n' \
    "$REPO" "$COMMIT" "$VERSION" "$ALPINE" "$(tr '\n' ' ' < "$W/b/linked.txt")" "$built" > "$S/BUILD-INFO"

# BUILD-MANIFEST.tsv: our lines replace the older ones of the same binaries; every other line stays as it is
M="$OUTROOT/$BIN/BUILD-MANIFEST.tsv"
[ -f "$M" ] || printf 'binary\tsha256\tsource\ttoolchain\n' > "$M"
TAB="$(printf '\t')"
while IFS="$TAB" read -r b rest; do
    cut -f1 "$NEW" | grep -qx "$b" || printf '%s\t%s\n' "$b" "$rest"
done < "$M" > "$M.tmp"
cat "$NEW" >> "$M.tmp"
mv "$M.tmp" "$M"
rm -f "$NEW"

#!/bin/bash
# Build the Windows installer of the desktop app: dist/twinax-lab-setup-<version>.exe. Cross-compiled and packed in a
# container (mingw-w64, NSIS) under a memory cap, with this computer's own Rust (once: rustup target add
# x86_64-pc-windows-gnu). DIST=<dir>: output folder. TESTS=<dir>: the app's unit tests as a Windows program, put there too.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; D="$ROOT/twinax/desktop"; DIST="${DIST:-$ROOT/dist}"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/twinax-desktop"; IMG=localhost/twinax-desktop-win-build:24.04; TRIPLE=x86_64-pc-windows-gnu
V=${VERSION:-$(python3 -c "import re; print(re.search(r'^VERSION = \"(.+)\"', open('$ROOT/twinax/core.py').read(), re.M).group(1))")}
KEY="${TWINAX_RELEASE_KEY:-$(python3 -c "import sys; sys.path.insert(0, '$ROOT/twinax'); import l6g_release_keys as k; print(','.join(k.KEYS))")}"      # whose releases the app takes as updates
case "$V" in *.*.*) CV=$V ;; *) CV=$V.0 ;; esac
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$CACHE/target-win" "$CACHE/cargo" "$DIST" "$T/in"
podman image exists "$IMG" || podman build -q -t "$IMG" - <<'D'
FROM docker.io/library/ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends build-essential ca-certificates gcc-mingw-w64-x86-64 g++-mingw-w64-x86-64 binutils-mingw-w64-x86-64 nsis && rm -rf /var/lib/apt/lists/*
D
SRC="$CACHE/src-win"                                              # kept between builds: an unchanged source is not compiled again
mkdir -p "$SRC"; rsync -a --checksum --delete --exclude=/target --exclude=/gen --exclude=/permissions --exclude=/Cargo.toml "$D/" "$SRC/"
sed "0,/^version = .*/s//version = \"$CV\"/" "$D/Cargo.toml" > "$T/Cargo.toml"
cmp -s "$T/Cargo.toml" "$SRC/Cargo.toml" || cp "$T/Cargo.toml" "$SRC/Cargo.toml"
python3 - "$ROOT" "$T/in/open-link.ps1" <<'P'
# the helper pack's own script, its server given by the app at each link instead of written into it
import sys; sys.path.insert(0, sys.argv[1] + "/twinax")
import l6g_helpers as h
s = h.WIN_HELPER
for a, b in (("$Server = '@SERVER@'", "$Server = $env:TWINAX_SERVER"), ("$Pin = '@PIN@'\n", ""),
             ('  if ($proto -eq "https" -and -not $Pin) { Fail "This helper pack has no key of the server\'s certificate: download it again from the server\'s https page." }\n', ""),
             ('  $pinned = $(if ($proto -eq "https") { "--pinnedpubkey sha256//$Pin " } else { "" })\n', ""),
             ('-s -N -k $pinned`"', '-s -N `"')):                      # https: the window took the certificate, curl checks it too
    assert s.count(a) == 1, a
    s = s.replace(a, b)
assert "@" + "SERVER" not in s and "$Pin" not in s
open(sys.argv[2], "w", encoding="utf-8-sig", newline="\r\n").write(s)
P
TC="$(rustc --print sysroot)"
in_box() { podman run --rm --memory="${DESKTOP_MEM:-4g}" --cpus="${DESKTOP_CPUS:-4}" --security-opt label=disable \
    -v "$TC:/rust:ro" -v "$T:/t" -v "$SRC:/src" -v "$CACHE/target-win:/target" -v "$CACHE/cargo:/cargo" -w /src \
    -e PATH=/rust/bin:/usr/bin:/bin -e CARGO_HOME=/cargo -e CARGO_TARGET_DIR=/target -e TWINAX_RELEASE_KEY="$KEY" "$IMG" sh -ec "$1"; }
in_box "cargo build --release -q --target $TRIPLE; cargo tree -q --target $TRIPLE --prefix none -e normal --no-dedupe > /t/crates.txt"
if [ -n "${TESTS:-}" ]; then
    in_box "cargo test --release -q --no-run --target $TRIPLE --message-format=json > /t/tests.json"
    exe=$(grep -o '"executable":"[^"]*"' "$T/tests.json" | tail -1 | cut -d'"' -f4)
    mkdir -p "$TESTS"; cp "$CACHE/target-win/${exe#/target/}" "$TESTS/tests.exe"
fi
R="$CACHE/target-win/$TRIPLE/release"
CARGO_HOME="$CACHE/cargo" python3 "$ROOT/tools/crate-licenses.py" --desktop "$T/crates.txt" "$T/in/THIRD-PARTY-CRATES.txt"
cp "$R/twinax-desktop.exe" "$R/WebView2Loader.dll" "$ROOT/tools/desktop-win/WEBVIEW2-LICENSE.txt" "$ROOT/twinax/app/public/fonts/OFL-redhattext.txt" "$D/icons/icon.png" "$T/in/"
cp "$ROOT/twinax/LICENSE" "$T/in/LICENSE.txt"
cp "$ROOT/tools/desktop-win/setup.nsi" "$ROOT/tools/desktop-win/side.bmp" "$D/icons/icon.ico" "$T/"
in_box "cd /t && makensis -V2 -WX -DVERSION=$V -DVERSION4=$CV.0 setup.nsi"
mv "$T/twinax-lab-setup.exe" "$DIST/twinax-lab-setup-$V.exe"; ls -la "$DIST/twinax-lab-setup-$V.exe"

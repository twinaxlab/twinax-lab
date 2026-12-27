#!/bin/bash
# Build the desktop app: dist/twinax-desktop_<version>_amd64.deb and dist/twinax-desktop-<version>-1.x86_64.rpm.
# Compiled in an Ubuntu 22.04 container (its C library is the oldest supported one), under a memory cap, with this
# computer's own Rust. DIST=<dir>: output folder.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; D="$ROOT/twinax/desktop"; DIST="${DIST:-$ROOT/dist}"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/twinax-desktop"; IMG=localhost/twinax-desktop-build:22.04-2
V=${VERSION:-$(python3 -c "import re; print(re.search(r'^VERSION = \"(.+)\"', open('$ROOT/twinax/core.py').read(), re.M).group(1))")}
KEY="${TWINAX_RELEASE_KEY:-$(python3 -c "import sys; sys.path.insert(0, '$ROOT/twinax'); import l6g_release_keys as k; print(','.join(k.KEYS))")}"      # whose releases the app takes as updates
case "$V" in *.*.*) CV=$V ;; *) CV=$V.0 ;; esac                     # cargo wants three numbers: 1.0 is 1.0.0 there
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$CACHE/target" "$CACHE/cargo" "$DIST"
podman image exists "$IMG" || podman build -q -t "$IMG" - <<'D'
FROM docker.io/library/ubuntu:22.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends build-essential pkg-config file ca-certificates libwebkit2gtk-4.1-dev libgtk-3-dev librsvg2-dev libssl-dev rpm curl && rm -rf /var/lib/apt/lists/*
D
SRC="$CACHE/src"                                                  # kept between builds: an unchanged source is not compiled again
mkdir -p "$SRC"; rsync -a --checksum --delete --exclude=/target --exclude=/gen --exclude=/permissions --exclude=/Cargo.toml "$D/" "$SRC/"
sed "0,/^version = .*/s//version = \"$CV\"/" "$D/Cargo.toml" > "$T/Cargo.toml"
cmp -s "$T/Cargo.toml" "$SRC/Cargo.toml" || cp "$T/Cargo.toml" "$SRC/Cargo.toml"
python3 - "$ROOT" "$T/open-link" <<'P'
# the helper pack's own script, its server given by the app at each link instead of written into it
import sys; sys.path.insert(0, sys.argv[1] + "/twinax")
import l6g_helpers as h
s = h.LINUX_HELPER
for a, b in (("server='@SERVER@'", 'server="$TWINAX_SERVER"'), ("pin='@PIN@'", "pin="),
             ('if [ "$proto" = https ]; then', 'if [ -n "$pin" ]; then')):     # https: the window took the certificate, curl checks it too
    assert s.count(a) == 1, a
    s = s.replace(a, b)
open(sys.argv[2], "w").write(s)
P
TC="$(rustc --print sysroot)"
podman run --rm --memory="${DESKTOP_MEM:-4g}" --cpus="${DESKTOP_CPUS:-4}" --security-opt label=disable \
    -v "$TC:/rust:ro" -v "$SRC:/src" -v "$CACHE/target:/target" -v "$CACHE/cargo:/cargo" -w /src \
    -e PATH=/rust/bin:/usr/bin:/bin -e CARGO_HOME=/cargo -e CARGO_TARGET_DIR=/target -e TWINAX_RELEASE_KEY="$KEY" \
    "$IMG" sh -c "${DESKTOP_RUN:-cargo test --release -q && cargo build --release -q && cargo tree -q --prefix none -e normal --no-dedupe > /src/crates.txt}"
[ -f "$D/Cargo.lock" ] || cp "$SRC/Cargo.lock" "$D/Cargo.lock"
P="$T/p"
mkdir -p "$P/usr/share/doc/twinax-desktop"
CARGO_HOME="$CACHE/cargo" python3 "$ROOT/tools/crate-licenses.py" --desktop "$SRC/crates.txt" "$P/usr/share/doc/twinax-desktop/THIRD-PARTY-CRATES.txt"
install -Dm644 "$ROOT/twinax/app/public/fonts/OFL-redhattext.txt" "$P/usr/share/doc/twinax-desktop/OFL-redhattext.txt"
install -Dm755 "$CACHE/target/release/twinax-desktop" "$P/usr/bin/twinax-desktop"
install -Dm755 "$T/open-link" "$P/usr/lib/twinax-desktop/open-link"
install -Dm644 "$D/icons/icon.png" "$P/usr/share/icons/hicolor/128x128/apps/twinax-desktop.png"
install -Dm644 "$D/icons/icon.svg" "$P/usr/share/icons/hicolor/scalable/apps/twinax-desktop.svg"
install -Dm644 "$ROOT/twinax/LICENSE" "$P/usr/share/doc/twinax-desktop/LICENSE"
install -Dm644 /dev/stdin "$P/usr/share/applications/twinax-desktop.desktop" <<'X'
[Desktop Entry]
Type=Application
Name=twinax lab
Comment=Network labs on your twinax lab server
Exec=twinax-desktop
Icon=twinax-desktop
Terminal=false
Categories=Network;Education;
StartupWMClass=twinax-desktop
X
cp -a "$P" "$T/deb"; mkdir "$T/deb/DEBIAN"
cat > "$T/deb/DEBIAN/control" <<X
Package: twinax-desktop
Version: $V
Architecture: amd64
Maintainer: twinax lab authors
Depends: libc6 (>= 2.34), libwebkit2gtk-4.1-0, libgtk-3-0 | libgtk-3-0t64, xdg-utils, curl
Recommends: wireshark, pkexec | policykit-1, telnet | inetutils-telnet, libnotify-bin
Section: net
Priority: optional
Description: twinax lab on the desktop
 A window to a twinax lab server. Consoles open in your terminal and live captures in Wireshark, with nothing to set up.
X
dpkg-deb --root-owner-group --build "$T/deb" "$DIST/twinax-desktop_${V}_amd64.deb" >/dev/null
cat > "$T/d.spec" <<X
Name: twinax-desktop
Version: $V
Release: 1
Summary: twinax lab on the desktop
License: Apache-2.0
# what the program loads, never a package's name: Fedora and openSUSE name them differently
Requires: libwebkit2gtk-4.1.so.0()(64bit), libgtk-3.so.0()(64bit), libsoup-3.0.so.0()(64bit), libc.so.6(GLIBC_2.34)(64bit), /usr/bin/xdg-open, /usr/bin/curl
Recommends: wireshark, /usr/bin/pkexec, telnet, libnotify
AutoReqProv: no
%define _build_id_links none
%define _buildhost twinax
%define __os_install_post %{nil}
%description
A window to a twinax lab server. Consoles open in your terminal and live captures in Wireshark, with nothing to set up.
%install
cp -a "$P/." "%{buildroot}/"
%files
/usr/bin/twinax-desktop
/usr/lib/twinax-desktop
/usr/share/applications/twinax-desktop.desktop
/usr/share/icons/hicolor/128x128/apps/twinax-desktop.png
/usr/share/icons/hicolor/scalable/apps/twinax-desktop.svg
/usr/share/doc/twinax-desktop
X
rpmbuild -bb --quiet --target x86_64 --define "_topdir $T/rpm" --define "_rpmdir $T/out" "$T/d.spec" >/dev/null
cp "$T"/out/x86_64/*.rpm "$DIST/"
ls -la "$DIST"/twinax-desktop[_-]"$V"*

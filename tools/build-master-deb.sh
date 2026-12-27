#!/bin/sh
# Build dist/twinax-master_<version>_all.deb: what a twinax lab master runs, on a machine without EVE-NG (its preinst refuses
# one and changes nothing there; never a Conflicts on EVE-NG's packages: apt would remove them to resolve it).
#   - the twinax server, installed by its own install.sh exactly like twinax/deploy.sh does
#   - the host's own agent: Depends on twinax-agent, run on port 8492 (the server holds 8491); the server pairs it by
#     itself within a minute. It is an ordinary member: it installs twinax's QEMU from the server like every member (no
#     QEMU binary is in this package: NOTICE), runs this host's devices and moves them like any member's.
# The files and the maintainer scripts are tools/build-master/ (the same for the rpm and the tar: full review 12-06, A9).
# usage: build-master-deb.sh          (DIST=<dir>: output folder; TWINAX_APP_BUILT=1: the app is already built)
# Install (on the master):  sudo apt install ./twinax-agent_<v>_all.deb ./twinax-master_<v>_all.deb
# Remove:                   sudo apt remove twinax-master   (the server's code goes; /var/lib/twinax/data and backups stay)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; E="$ROOT/twinax"; B="$ROOT/tools/build-master"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
V=$(python3 -c "import re; print(re.search(r'^VERSION = \"(.+)\"', open('$E/core.py').read(), re.M).group(1))")
A=$(python3 -c "import sys; sys.path.insert(0, '$E/agent'); import twinax_agent; print(twinax_agent.VERSION)")
P="$T/p"
sh "$B/payload.sh" "$P" /lib/systemd                # /lib on Debian and Ubuntu, as the packages before (a move between the
install -d "$P/DEBIAN"                              # two aliased folders can lose the file on merged-/usr systems)
cat > "$P/DEBIAN/control" <<EOF
Package: twinax-master
Version: $V
Architecture: all
Maintainer: twinax lab authors
Depends: twinax-agent (>= $A), python3 (>= 3.10) | python3.10 | python3.11 | python3.12 | python3.13 | python3.14, python3-yaml, git, openssh-client
Recommends: dnsmasq-base, termshark, tshark, python3-asyncssh
Section: net
Priority: optional
Description: twinax lab master: the server and this host's own agent
 The twinax lab server on its own (no EVE-NG, Apache, PHP or MySQL) and a twinax-agent on port 8492 that the server pairs
 by itself, so this host's devices run and move like any member's. It installs only on a machine without EVE-NG: its
 preinst refuses one (/opt/unetlab) before anything of it is unpacked, and EVE-NG is never touched.
EOF
for s in preinst postinst prerm postrm; do install -m 755 "$B/$s" "$P/DEBIAN/$s"; done
DIST="${DIST:-$ROOT/dist}"          # DIST=<dir>: build elsewhere (a test never overwrites a package in dist/)
mkdir -p "$DIST"
OUT="$DIST/twinax-master_${V}_all.deb"
dpkg-deb --root-owner-group --build "$P" "$OUT" >/dev/null
echo "$OUT"

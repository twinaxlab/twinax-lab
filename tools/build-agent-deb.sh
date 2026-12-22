#!/bin/sh
# Build dist/twinax-agent_<version>_all.deb from twinax/agent (run from anywhere). The package was twinax-agent before Part 8
# step 4; its files keep that internal name (/usr/lib/twinax-agent, the twinax-* units), so it replaces twinax-agent in place.
# TWINAX_DIST=<folder> writes it there instead: a test builds into a folder of its own. It built into dist/, and every run of
# the unit tests replaced the package that was installed on the machines with whatever the tree held that minute: the file
# named as the undo of a deploy was no longer what the machines ran (found 2026-11-27).
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; A="$ROOT/twinax/agent"
# the helpers built from twinax/native/console are of today's source, or no package (fault 37: an outdated recorder went in
# without a word)
python3 "$ROOT/tools/native-src-hash.py" check "$A/bin" x86_64/twinax-console x86_64/twinax-iol x86_64/twinax-units
V=$(python3 -c "import sys; sys.path.insert(0, '$A'); import twinax_agent; print(twinax_agent.VERSION)")
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
install -d "$T/DEBIAN" "$T/usr/lib/twinax-agent" "$T/usr/sbin" "$T/lib/systemd/system" "$T/lib/systemd/system-sleep" "$T/usr/lib/sysctl.d"
sed "s/@VERSION@/$V/g" "$A/debian/control" > "$T/DEBIAN/control"
install -m 755 "$A/debian/preinst" "$A/debian/postinst" "$A/debian/prerm" "$A/debian/postrm" "$T/DEBIAN/"
install -m 644 "$A"/*.py "$T/usr/lib/twinax-agent/"
install -m 755 "$A/twinax-console-run" "$A/twinax-python" "$T/usr/lib/twinax-agent/"   # twinax-python: the newest python 3.10+ (A10)
install -m 755 "$ROOT/tools/agent-selinux/twinax-selinux" "$T/usr/lib/twinax-agent/"                # SELinux labels (L9), run by postinst
install -D -m 644 "$ROOT/tools/agent-selinux/twinax_agent.cil" "$T/usr/lib/twinax-agent/selinux/twinax_agent.cil"
[ -d "$A/bin" ] && cp -a "$A/bin" "$T/usr/lib/twinax-agent/"                  # native helpers (tools/build-native.sh), one folder per processor type
rm -rf "$T/usr/lib/twinax-agent/bin/aarch64"; [ ! -f "$T/usr/lib/twinax-agent/bin/BUILD-MANIFEST.tsv" ] || sed -i '/^aarch64\//d' "$T/usr/lib/twinax-agent/bin/BUILD-MANIFEST.tsv"   # x86-64 only (owner, 12-05)
printf '#!/bin/sh\nexec /usr/lib/twinax-agent/twinax-python /usr/lib/twinax-agent/twinax_agent.py "$@"\n' > "$T/usr/sbin/twinax-agent"
chmod 755 "$T/usr/sbin/twinax-agent"
install -m 644 "$A"/systemd/*.service "$T/lib/systemd/system/"
install -m 755 "$A/systemd/twinax-agent-sleep" "$T/lib/systemd/system-sleep/twinax-agent"
install -m 644 "$A/sysctl/90-twinax.conf" "$T/usr/lib/sysctl.d/"
install -m 644 "$ROOT/tools/agent-needrestart.conf" "$T/usr/lib/twinax-agent/needrestart.conf"   # put in place by postinst (A2)
sh "$ROOT/tools/agent-docs.sh" "$T"                  # licence files (audit 2026-12-04)
OUT="${TWINAX_DIST:-$ROOT/dist}"
mkdir -p "$OUT"
dpkg-deb --root-owner-group --build "$T" "$OUT/twinax-agent_${V}_all.deb" >/dev/null
echo "$OUT/twinax-agent_${V}_all.deb"

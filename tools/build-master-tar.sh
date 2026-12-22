#!/bin/sh
# Build dist/twinax-master-<version>.tar.gz for machines without deb or rpm: the same files and maintainer scripts as the
# .deb and the .rpm (tools/build-master/: full review 12-06, A9). Its install.sh needs the agent's tar installed first.
# usage: build-master-tar.sh          (DIST=<dir>: output folder; TWINAX_APP_BUILT=1: the app is already built)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; E="$ROOT/twinax"; B="$ROOT/tools/build-master"
V=$(python3 -c "import re; print(re.search(r'^VERSION = \"(.+)\"', open('$E/core.py').read(), re.M).group(1))")
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; N="twinax-master-$V"
sh "$B/payload.sh" "$T/$N/files" /usr/lib/systemd
# what goes where, with its mode, written here: the unpacked copy's own modes are never read (a noexec /tmp, a copy that
# lost them; review of the fixes 12-06, item 10b). Files only (the payload has no links): 755 if it runs, else 644.
if find "$T/$N/files" ! -type f ! -type d | grep -q .; then echo "the master payload holds something not a file or folder" >&2; exit 1; fi
(cd "$T/$N/files" && find . -type f -printf '%m\t/%P\n' | sort -k2) | awk -F'\t' '{ print (($1 ~ /[1357]/) ? "755" : "644") "\t" $2 }' > "$T/$N/files.list"
install -d "$T/$N/scripts"
for s in preinst postinst prerm postrm; do install -m 755 "$B/$s" "$T/$N/scripts/$s"; done
cat > "$T/$N/install.sh" <<'EOF'
#!/bin/sh
# Install the twinax lab master (run as root), after the agent's tar (sh twinax-agent-<v>/install.sh).
set -e
D="$(cd "$(dirname "$0")" && pwd)"
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
[ -f /usr/lib/twinax-agent/twinax_agent.py ] || { echo "install the agent first (twinax-agent-<version>.tar.gz: sh install.sh): nothing was changed" >&2; exit 1; }
sh "$D/scripts/preinst" "$([ -d /usr/lib/twinax-master ] && echo upgrade || echo install)"
# the server's copy is replaced whole, by one rename (the folder made new beside its place); the units file by file
umask 022
rm -rf /usr/lib/.twinax-master.new /usr/lib/.twinax-master.old
TAB="$(printf '\t')"
while IFS="$TAB" read -r m f; do                 # by the list's modes, never the unpacked copy's (review of the fixes, 10b)
    case "$f" in /usr/lib/twinax-master/*) ;; *) continue ;; esac
    install -D -o 0 -g 0 -m "$m" "$D/files$f" "/usr/lib/.twinax-master.new/${f#/usr/lib/twinax-master/}"
done < "$D/files.list"
[ ! -d /usr/lib/twinax-master ] || mv /usr/lib/twinax-master /usr/lib/.twinax-master.old
mv /usr/lib/.twinax-master.new /usr/lib/twinax-master; rm -rf /usr/lib/.twinax-master.old
install -D -o 0 -g 0 -m 644 "$D/files/etc/systemd/system/twinax-agent.service.d/twinax-master.conf" /etc/systemd/system/twinax-agent.service.d/twinax-master.conf
install -D -o 0 -g 0 -m 644 "$D/files/usr/lib/systemd/system/twinax-master-down.service" /usr/lib/systemd/system/twinax-master-down.service
install -D -o 0 -g 0 -m 755 "$D/files/usr/lib/systemd/system-sleep/twinax-master" /usr/lib/systemd/system-sleep/twinax-master
install -D -o 0 -g 0 -m 755 "$D/scripts/prerm" /usr/share/twinax-master/prerm
install -D -o 0 -g 0 -m 755 "$D/scripts/postrm" /usr/share/twinax-master/postrm
install -D -o 0 -g 0 -m 755 "$D/uninstall.sh" /usr/share/twinax-master/uninstall.sh
sh "$D/scripts/postinst" configure
echo "twinax lab master installed (remove: sh /usr/share/twinax-master/uninstall.sh)"
EOF
cat > "$T/$N/uninstall.sh" <<'EOF'
#!/bin/sh
# Remove the twinax lab master (run as root): its code goes; /var/lib/twinax/data and /var/lib/twinax/backups stay.
set -e
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT              # postrm, kept while its folder goes (0700, unguessable name)
cp /usr/share/twinax-master/postrm "$W/postrm"
sh /usr/share/twinax-master/prerm remove
rm -rf /usr/lib/twinax-master /usr/share/twinax-master
rm -f /etc/systemd/system/twinax-agent.service.d/twinax-master.conf /usr/lib/systemd/system/twinax-master-down.service \
      /usr/lib/systemd/system-sleep/twinax-master
sh "$W/postrm" remove
EOF
chmod 755 "$T/$N/install.sh" "$T/$N/uninstall.sh"
DIST="${DIST:-$ROOT/dist}"
mkdir -p "$DIST"
tar -C "$T" --owner=0 --group=0 -czf "$DIST/$N.tar.gz" "$N"
echo "$DIST/$N.tar.gz"

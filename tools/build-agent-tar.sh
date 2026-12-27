#!/bin/sh
# Build dist/twinax-agent-<version>.tar.gz for distributions without deb or rpm: the same files plus install.sh /
# uninstall.sh, which run the very scripts the .deb runs (one behaviour everywhere). Its files keep the internal name
# twinax-agent (/usr/lib/twinax-agent, /usr/share/twinax-agent: Part 8 step 4), so it installs over a twinax-agent tar.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; A="$ROOT/twinax/agent"
# the helpers built from twinax/native/console are of today's source, or no package (fault 37: an outdated recorder went in
# without a word)
python3 "$ROOT/tools/native-src-hash.py" check "$A/bin" x86_64/twinax-console x86_64/twinax-iol x86_64/twinax-units
V=$(python3 -c "import sys; sys.path.insert(0, '$A'); import twinax_agent; print(twinax_agent.VERSION)")
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; N="twinax-agent-$V"; F="$T/$N/files"
install -d "$F/usr/lib/twinax-agent" "$F/usr/sbin" "$F/usr/lib/systemd/system" "$F/usr/lib/systemd/system-sleep" "$F/usr/lib/sysctl.d" "$T/$N/scripts"
install -m 644 "$A"/*.py "$F/usr/lib/twinax-agent/"
install -m 644 "$ROOT/tools/agent-needrestart.conf" "$F/usr/lib/twinax-agent/needrestart.conf"   # postinst puts it in place (A2)
install -m 755 "$A/twinax-console-run" "$A/twinax-python" "$F/usr/lib/twinax-agent/"   # twinax-python: the newest python 3.10+ (A10)
install -m 755 "$ROOT/tools/agent-selinux/twinax-selinux" "$F/usr/lib/twinax-agent/"                # SELinux labels (L9), run by postinst
install -D -m 644 "$ROOT/tools/agent-selinux/twinax_agent.cil" "$F/usr/lib/twinax-agent/selinux/twinax_agent.cil"
[ -d "$A/bin" ] && cp -a "$A/bin" "$F/usr/lib/twinax-agent/"                  # native helpers (tools/build-native.sh), one folder per processor type
rm -rf "$F/usr/lib/twinax-agent/bin/aarch64"; [ ! -f "$F/usr/lib/twinax-agent/bin/BUILD-MANIFEST.tsv" ] || sed -i '/^aarch64\//d' "$F/usr/lib/twinax-agent/bin/BUILD-MANIFEST.tsv"   # x86-64 only (owner, 12-05)
printf '#!/bin/sh\nexec /usr/lib/twinax-agent/twinax-python /usr/lib/twinax-agent/twinax_agent.py "$@"\n' > "$F/usr/sbin/twinax-agent"
chmod 755 "$F/usr/sbin/twinax-agent"
install -m 644 "$A"/systemd/*.service "$F/usr/lib/systemd/system/"
install -m 755 "$A/systemd/twinax-agent-sleep" "$F/usr/lib/systemd/system-sleep/twinax-agent"
install -m 644 "$A/sysctl/90-twinax.conf" "$F/usr/lib/sysctl.d/"
sh "$ROOT/tools/agent-docs.sh" "$F"                  # licence files (audit 2026-12-04)
install -m 755 "$A/debian/preinst" "$A/debian/postinst" "$A/debian/prerm" "$A/debian/postrm" "$T/$N/scripts/"
install -m 755 "$ROOT/tools/agent-tar/hostdeps" "$T/$N/scripts/"                # what the .deb's Depends bring (L9)
# install.sh puts the package's files in place by this list: regular files only (a link or other kind would be lost),
# each with its mode, written here: the unpacked copy's own modes are not read (a noexec /tmp reads as "not executable":
# full review 12-06, A5). A line is "<mode>\t<path>".
if (cd "$F" && find . ! -type f ! -type d | grep -q .); then echo "build-agent-tar: not a regular file in the package:" >&2; (cd "$F" && find . ! -type f ! -type d) >&2; exit 1; fi
(cd "$F" && find . -type f -printf '%m\t/%P\n' | sort -t "$(printf '\t')" -k2) > "$T/$N/files.list"
if grep -qvE '^(644|755)	/' "$T/$N/files.list"; then echo "build-agent-tar: a file is neither 644 nor 755:" >&2; grep -vE '^(644|755)	/' "$T/$N/files.list" >&2; exit 1; fi
cat > "$T/$N/install.sh" <<'EOF'
#!/bin/sh
# Install the twinax agent (run as root). What it needs comes from this machine's own package manager, as the .deb's and
# the .rpm's dependencies do: first what the agent itself runs on (hostdeps), then what the devices need (twinax-agent deps).
set -e
D="$(cd "$(dirname "$0")" && pwd)"
R="${TWINAX_ROOT:-}"                                 # another root than / (the tests install into a folder of their own)
[ -n "$R" ] || [ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
sh "$D/scripts/preinst" install                    # no systemd running: refused before anything is copied (M-42)
sh "$D/scripts/hostdeps"                           # python3, ip, openssl, ping, sysctl; says what to install when it cannot
NP="$D/files/usr/lib/twinax-agent/twinax-python"    # the newest python 3.10+ (A10), run by sh: never by this copy's modes (A5)
# deps step: start
# from the unpacked files, before anything is copied: an agent already installed keeps running through this step, however
# long this machine's package manager takes (sixth review 12-06). An agent's own update skips it (TWINAX_SKIP_DEPS=1):
# twinax-agent-deps.service, which postinst starts, does it there (full review 12-06, A17).
if [ -z "${TWINAX_SKIP_DEPS:-}" ]; then
echo "installing what the devices need (QEMU, containers, IOL, link tools) with this machine's package manager..."
# bounded like twinax-agent-deps.service (TimeoutStartSec): a package manager that hangs never holds the install. Only the
# Python driver is stopped (--foreground): a package manager it started finishes its transaction, never cut mid-way (A17)
LIMIT=${TWINAX_DEPS_LIMIT:-1800}; rc=0
if command -v timeout >/dev/null 2>&1; then
    PYTHONDONTWRITEBYTECODE=1 timeout --foreground -k 30 "$LIMIT" sh "$NP" "$D/files/usr/lib/twinax-agent/twinax_agent.py" deps >/dev/null 2>&1 || rc=$?
else
    PYTHONDONTWRITEBYTECODE=1 sh "$NP" "$D/files/usr/lib/twinax-agent/twinax_agent.py" deps >/dev/null 2>&1 || rc=$?
fi
if [ "$rc" = 124 ] || [ "$rc" = 137 ]; then
    echo "  the step did not finish within $((LIMIT / 60)) minutes ($LIMIT s) and was stopped: the agent is installed anyway;" \
         "once this machine's package manager answers again, run: twinax-agent deps"
fi
sh "$NP" - "$R/var/lib/twinax-agent/deps.json" <<'PY' || true
import json, sys
try:
    r = json.load(open(sys.argv[1]))
    r = r if isinstance(r, dict) else {"failed": ["the step's report was not readable"]}
except (OSError, ValueError):
    r = {"failed": ["the step did not run (no /var/lib/twinax-agent/deps.json)"]}
left = (r.get("not_offered") or []) + (r.get("failed") or [])
if r.get("installed"):
    print("  installed: " + ", ".join(r["installed"]))
elif not left:
    print("  everything was already here")
for line in left:
    print("  NOT INSTALLED: " + line)
if left:
    print("  The agent runs without them and twinax shows which device types this machine cannot run. Install them with"
          " this machine's package manager, then run: twinax-agent deps")
PY
fi
# deps step: end
# An update never stops the agent while its files change; postinst ends it with one restart on the new files, whatever
# installed it before (this tar, a .deb, an .rpm), a unit between two of its own restarts included (A14).
# The files go in by the package's list, never as a tree copied onto / (that carried the unpacked folders' owner and modes
# onto /, /usr, ..., and failed where /usr/sbin is a link). (1) each new file beside its place, made new (root's, 644 or
# 755): a failure (a full disk) removes them all and no file was changed; (2) renames only: a running agent, a device
# helper or a reader sees the old file or the new one, never half of one (seventh review 12-06).
umask 022
OWN=""; [ -n "$R" ] || OWN="-o 0 -g 0"
TAB="$(printf '\t')"; P="$(mktemp)"; OLD="$(mktemp)"; trap 'rm -f "$P" "$OLD"' EXIT
while IFS="$TAB" read -r m f; do
    case "$m" in 644|755) ;; *) echo "twinax-agent: files.list is damaged ($m $f): nothing was changed" >&2; exit 1 ;; esac
    printf '%s\t%s\t%s\n' "$m" "$D/files$f" "$f"
done < "$D/files.list" > "$P"
for x in 644:files.list:files.list 755:scripts/prerm:prerm 755:scripts/postrm:postrm 755:uninstall.sh:uninstall.sh; do
    y=${x#*:}; printf '%s\t%s\t%s\n' "${x%%:*}" "$D/${y%%:*}" "/usr/share/twinax-agent/${y##*:}" >> "$P"
done
# the files the installed version listed (a line is "<mode>\t<path>", or "<path>" before 0.8.0): those this one no longer
# has go after the renames (full review 12-06, A18)
[ ! -f "$R/usr/share/twinax-agent/files.list" ] || sed "s/.*$TAB//" "$R/usr/share/twinax-agent/files.list" > "$OLD"
new() { printf '%s/.twinax-new.%s' "$R${1%/*}" "${1##*/}"; }      # a leading dot: systemd skips it in its unit folders
while IFS="$TAB" read -r m s f; do
    if ! { mkdir -p "$R${f%/*}" && install $OWN -m "$m" "$s" "$(new "$f")"; }; then
        while IFS="$TAB" read -r m s f; do rm -f "$(new "$f")"; done < "$P"
        echo "twinax-agent: its files could not be put in place (said above): no installed file was changed" >&2
        exit 1
    fi
done < "$P"
while IFS="$TAB" read -r m s f; do
    if ! mv -f "$(new "$f")" "$R$f"; then                   # a rename refused (said above): no new file is left beside its place
        while IFS="$TAB" read -r m s f; do rm -f "$(new "$f")"; done < "$P"
        echo "twinax-agent: the install stopped while its files were renamed in (said above): run this installer again" >&2
        exit 1
    fi
done < "$P"
cut -f3 "$P" | sort > "$P.now"
sort -u "$OLD" | comm -23 - "$P.now" | while IFS= read -r f; do
    case "$f" in /*/../*|*/..|"") continue ;; /usr/*|/lib/*|/etc/*) rm -f "$R$f" ;; esac
done
rm -f "$P.now"; rm -rf "$R/usr/lib/twinax-agent/__pycache__"     # Python's cache of the code just replaced
rc=0; sh "$D/scripts/postinst" configure || rc=$?
[ "$rc" = 0 ] || exit "$rc"
echo "twinax-agent installed: add this machine by its IP in twinax lab > Machines, Add machine (remove: sh /usr/share/twinax-agent/uninstall.sh)"
EOF
cat > "$T/$N/uninstall.sh" <<'EOF'
#!/bin/sh
# Remove the twinax agent and everything it made (run as root). Add "purge" to also delete its keys and device disks.
set -e
D=/usr/share/twinax-agent
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
sh "$D/prerm" remove
# postrm runs after the files go: kept meanwhile in a folder of its own that only root can open (mktemp -d is 0700 and
# its name unguessable: never a fixed /tmp name another user could plant: full review 12-06, A16)
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
cp "$D/postrm" "$W/postrm"
TAB="$(printf '\t')"
sed "s/.*$TAB//" "$D/files.list" | while IFS= read -r f; do       # "<mode>\t<path>", or "<path>" before 0.8.0
    case "$f" in /*/../*|*/..|"") ;; /usr/*|/lib/*|/etc/*) rm -f "$f" ;; esac
done
rm -rf /usr/lib/twinax-agent "$D"
sh "$W/postrm" "$([ "$1" = purge ] && echo purge || echo remove)"
echo "twinax-agent removed"
EOF
chmod 755 "$T/$N/install.sh" "$T/$N/uninstall.sh"
OUT="${TWINAX_DIST:-$ROOT/dist}"                       # TWINAX_DIST: a test builds into a folder of its own (as the .deb)
mkdir -p "$OUT"
tar -C "$T" --owner=0 --group=0 -czf "$OUT/$N.tar.gz" "$N"
echo "$OUT/$N.tar.gz"

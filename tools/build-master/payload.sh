#!/bin/sh
# payload.sh <root> <unit dir> : the files of a twinax lab master package, the same for the deb, the rpm and the tar
# (tools/build-master-{deb,rpm,tar}.sh: one install.sh, one set of maintainer scripts; full review 12-06, A9).
#   <root>/usr/lib/twinax-master/server   the server, installed from there by its own install.sh (as twinax/deploy.sh does)
#   the agent's drop-in (port 8492 beside the server's 8491), twinax-master-down and its sleep hook
# TWINAX_APP_BUILT=1: the app is already built (a host without npm).
set -e
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; E="$ROOT/twinax"; M="$E/master"; P="$1"; U="$2"; L="$P/usr/lib/twinax-master"
# the helpers built from twinax/native/console, the agent's and twinax-term (its own manifest), are of today's source, or no
# package (fault 37: an outdated binary went in without a word)
python3 "$ROOT/tools/native-src-hash.py" check "$E/agent/bin" x86_64/twinax-console x86_64/twinax-iol x86_64/twinax-units
python3 "$ROOT/tools/native-src-hash.py" check "$E/bin" x86_64/twinax-term
install -d "$L/server" "$P/etc/systemd/system/twinax-agent.service.d" "$P$U/system" "$P$U/system-sleep"
[ -n "$TWINAX_APP_BUILT" ] || (cd "$E" && npm --prefix app run build --silent >/dev/null 2>&1) || { echo "the app build failed. With Node.js 22: cd twinax/app && npm ci && npm run build" >&2; exit 1; }
# an allow-list of what install.sh installs (plus the licence texts and the eBPF source), never the whole folder: no build
# caches (native/*/target), tests, app sources, .orig or .superseded leftovers (audit CB-22), and nothing of EVE-NG's
# (no PHP, Apache configuration or certificates, no patches-*.py or sharepod.py: full review 12-06, A21)
ALLOW="LICENSE NOTICE README.md install.sh naming.json twinax.service cli/twinax
       bin bpf catalogue devtypes symbols www devices eveapi labyaml movein webfront"
(cd "$E" && for f in $ALLOW agent/twinax-python; do [ -e "$f" ] || { echo "missing in twinax/: $f" >&2; exit 1; }; done
 tar --exclude=__pycache__ --exclude=target --exclude='*.orig' --exclude=bin/aarch64 --exclude=agent/bin/aarch64 \
     --exclude=agent/bin/bpf --exclude='patches-*.py' --exclude=sharepod.py \
     --exclude='agent/bin/*/dynamips' --exclude='agent/bin/*/nvram_export' --exclude=agent/bin/DYNAMIPS-COPYING \
     --exclude=agent/bin/DYNAMIPS-SOURCE.txt \
     -cf - $ALLOW ./*.py agent/*.py agent/twinax-python $( [ -d agent/bin ] && echo agent/bin )) | tar -C "$L/server" -xf -
for m in "$L/server/bin/BUILD-MANIFEST.tsv" "$L/server/agent/bin/BUILD-MANIFEST.tsv"; do
    [ ! -f "$m" ] || sed -i '/^aarch64\//d' "$m"                     # x86-64 only (owner, 12-05)
done
if find "$L/server" -name target -o -name '*.orig' -o -name '*.superseded' -o -name tests -o -name aarch64 | grep -q .; then
    echo "build cache, leftover or arm64 file in the package" >&2; exit 1
fi
# Dynamips (GPL-2.0) never in the master's package: the server never runs it (this host's devices run through its agent,
# whose package carries Dynamips with its complete source), so no GPL binary ships here without its source (review of
# the fixes 12-06, item 12)
if find "$L/server" -name dynamips -o -name nvram_export | grep -q .; then
    echo "a Dynamips binary is in the master package: it ships only with the agent's, beside its source" >&2; exit 1
fi
# what install.sh and NOTICE need is there (A1, A8): the master probes itself with the agent's code and helpers
for f in agent/twinax-python agent/bin/x86_64/twinax-console agent/bin/x86_64/twinax-iol agent/bin/x86_64/twinax-units agent/bin/x86_64/vpcs \
         bin/x86_64/twinax-term bin/MUSL-COPYRIGHT bin/THIRD-PARTY-CRATES.txt agent/bin/MUSL-COPYRIGHT agent/bin/VPCS-COPYING \
         www/vendor/SHA256SUMS www/app/index.html; do
    [ -f "$L/server/$f" ] || { echo "$f is not in the package and install.sh or NOTICE needs it: build it first" >&2; exit 1; }
done
printf '[Service]\n# this host also runs the twinax server, which holds 8491: the agent listens beside it\nEnvironment=TWINAX_AGENT_PORT=8492\n' \
    > "$P/etc/systemd/system/twinax-agent.service.d/twinax-master.conf"
chmod 644 "$P/etc/systemd/system/twinax-agent.service.d/twinax-master.conf"
# sleep and shutdown of this server: the members freeze / stop their devices (cluster plan 6)
install -m 755 "$M/twinax-master-down" "$L/twinax-master-down"
install -m 644 "$M/twinax-master-down.service" "$P$U/system/"
install -m 755 "$M/twinax-master-sleep" "$P$U/system-sleep/twinax-master"

#!/bin/sh
# agent-docs.sh <payload root> : the licence files every twinax-agent package carries (audit 2026-12-04, legal review item 7):
# twinax's licence and notice, the source and Makefile of the GPL eBPF object it ships (bin/bpf/twinax_cable.o), and a
# copyright file naming each part. Used by build-agent-{deb,rpm,tar}.sh, so the three packages carry the same.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; D="$1/usr/share/doc/twinax-agent"; B="$1/usr/lib/twinax-agent/bin"
SRCS="${TWINAX_DYN_SOURCES:-$ROOT/dist}"       # where build-dynamips.sh puts Dynamips' source (a test points at its own)
ls -d "$SRCS"/dynamips-*.sources >/dev/null 2>&1 || SRCS="${TWINAX_DYN_SOURCES:-$ROOT/tools}"       # the public copy carries it there
# Every helper NOTICE names is in the package, with its licence text; a GPL binary only with its source: a
# package that would ship without one is not built (full review 12-06, A8). Dynamips ships only when it was built
# (tools/build-dynamips.sh), and then with its source archive.
for f in x86_64/twinax-console x86_64/twinax-iol x86_64/twinax-units x86_64/vpcs bpf/twinax_cable.o \
         VPCS-COPYING MUSL-COPYRIGHT THIRD-PARTY-CRATES.txt BUILD-MANIFEST.tsv; do
    [ -f "$B/$f" ] || { echo "agent-docs: bin/$f is not in the package and NOTICE names it: build it first (tools/build-native.sh)" >&2; exit 1; }
done
DYN=""; for f in "$B"/*/dynamips "$B"/*/nvram_export; do [ -f "$f" ] && DYN=1; done      # either one is Dynamips
if [ -n "$DYN" ]; then
    [ -f "$B/DYNAMIPS-COPYING" ] && [ -f "$B/DYNAMIPS-SOURCE.txt" ] && ls "$SRCS"/dynamips-*.sources/dynamips-*.tar.gz >/dev/null 2>&1 || {
        echo "agent-docs: Dynamips (GPL-2.0) is in the package without its licence text or its complete source (dist/dynamips-*.sources/): run tools/build-dynamips.sh, or remove the binaries" >&2; exit 1; }
fi
install -d "$D"
install -m 644 "$ROOT/twinax/LICENSE" "$ROOT/twinax/NOTICE" "$D/"
install -m 644 "$ROOT/twinax/bpf/twinax_cable.bpf.c" "$ROOT/twinax/bpf/Makefile" "$ROOT/twinax/bpf/LICENSE-GPL-2.0" "$D/"
# Dynamips (GPL-2.0) is shipped as a binary: its source goes in the package with it. The libraries' own (14 MB) are beside
# the packages on the release page (tools/release.sh), as DYNAMIPS-SOURCE.txt says
if [ -n "$DYN" ]; then for s in "$SRCS"/dynamips-*.sources/dynamips-*.tar.gz; do install -m 644 "$s" "$D/"; done; fi
cat > "$D/copyright" <<'TXT'
twinax-agent: the member agent of twinax lab (its files keep the internal name twinax-agent).

Files: /usr/lib/twinax-agent/*.py, scripts and units
License: Apache-2.0 (LICENSE in this folder)

Files: /usr/lib/twinax-agent/bin/bpf/twinax_cable.o
License: GPL-2.0-only. Built from twinax_cable.bpf.c with the Makefile in this folder; the full GPL-2.0 text is
 LICENSE-GPL-2.0 in this folder.

Files: /usr/lib/twinax-agent/bin/*/vpcs
License: BSD-2-Clause (bin/VPCS-COPYING), VPCS 0.8.5 by Paul Meng, with twinax's patch (see NOTICE)

Files: /usr/lib/twinax-agent/bin/*/dynamips, /usr/lib/twinax-agent/bin/*/nvram_export
License: GPL-2.0 (bin/DYNAMIPS-COPYING). Dynamips 0.2.26 by Christophe Fillot and the GNS3 team, unmodified, run as
 separate programs. Its own source is the dynamips-*.tar.gz in this folder. libelf (GPL-2.0-or-later or
 LGPL-3.0-or-later), zlib (Zlib), zstd (BSD-3-Clause or GPL-2.0) and musl (MIT) are linked into it: bin/DYNAMIPS-SOURCE.txt
 says where the complete source, theirs included, is.

Files: /usr/lib/twinax-agent/bin/*/twinax-*
License: Apache-2.0 (ours), statically linked with Rust crates under MIT or Apache-2.0 and musl libc (MIT); see NOTICE
TXT
chmod 644 "$D/copyright"

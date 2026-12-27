#!/bin/bash
# One file per kind of computer, everything inside, for apt and for dnf or zypper systems alike; installed by one command
# (sh <file>). No repository, nothing to answer.
#   twinax-lab-desktop-<v>.run          the desktop app
#   twinax-lab-desktop-member-<v>.run   the app and the agent: a workstation whose cluster is somewhere else
#   twinax-lab-all-in-one-<v>.run       the app, the server and its agent
# Takes the newest build of each package from DIST (the version in core.py and twinax_agent.py). DIST=<dir>: that folder.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; DIST="${DIST:-$ROOT/dist}"
V=$(python3 -c "import re; print(re.search(r'^VERSION = \"(.+)\"', open('$ROOT/twinax/core.py').read(), re.M).group(1))")
A=$(python3 -c "import sys; sys.path.insert(0, '$ROOT/twinax/agent'); import twinax_agent; print(twinax_agent.VERSION)")
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
one() {   # one <file name> <what is installed> <packages...>
    local out="$DIST/$1-$V.run" what="$2" p f head; shift 2
    rm -rf "$T/in"; mkdir -p "$T/in"
    for p in "$@"; do
        case $p in
            desktop) f=("twinax-desktop_${V}_amd64.deb" "twinax-desktop-$V-1.x86_64.rpm") ;;
            agent) f=("twinax-agent_${A}_all.deb" "twinax-agent-$A-1.noarch.rpm"); cp "$ROOT/twinax/agent/debian/preinst" "$T/in/check-agent" ;;
            master) f=("twinax-master_${V}_all.deb" "twinax-master-$V-1.noarch.rpm"); cp "$ROOT/tools/build-master/preinst" "$T/in/check-master" ;;
        esac
        for f in "${f[@]}"; do cp "$DIST/$f" "$T/in/"; done
    done
    # the key the .rpm files are signed with (release.sh writes it beside them): a Fedora refuses them without it (Duet E-403)
    [ ! -f "$DIST/twinax-rpm-key.asc" ] || cp "$DIST/twinax-rpm-key.asc" "$T/in/"
    tar -C "$T/in" --owner=0 --group=0 --sort=name -cf "$T/in.tar" .
    sed -e "s/@WHAT@/$what/" -e "s/@VERSION@/$V/" -e "s/@SUM@/$(sha256sum < "$T/in.tar" | cut -d' ' -f1)/" "$ROOT/tools/bundle-head.sh" > "$out.part"
    cat "$T/in.tar" >> "$out.part"
    chmod 755 "$out.part"; mv "$out.part" "$out"; ls -la "$out"
}
one twinax-lab-desktop "the desktop app" desktop
one twinax-lab-desktop-member "the desktop app and the agent" desktop agent
one twinax-lab-all-in-one "the desktop app, the server and its agent" desktop agent master

#!/bin/sh
# twinax lab @VERSION@: installs @WHAT@ on this computer.   sh <this file>
set -e
say() { echo "twinax lab: $1" >&2; exit 1; }
[ -f "$0" ] || say "Download the file first, then run: sh <the file>"
[ "$(uname -m)" = x86_64 ] || say "It runs on x86-64 (Intel or AMD) computers; this one is $(uname -m). Nothing was installed."
if [ "$(id -u)" != 0 ]; then
    command -v sudo >/dev/null 2>&1 || say "Run it as root: sh $0"
    exec sudo sh "$0"
fi
# by the system's own package database: a Fedora can have apt installed too
if dpkg-query -W dpkg >/dev/null 2>&1; then pm=apt
elif command -v dnf >/dev/null 2>&1; then pm=dnf
elif command -v zypper >/dev/null 2>&1; then pm=zypper
else say "This file is for systems with apt, dnf or zypper. Nothing was installed."; fi
T=$(mktemp -d "${TMPDIR:-/var/tmp}/twinax.XXXXXX"); trap 'rm -rf "$T"' EXIT; trap 'exit 1' HUP INT TERM
at=$(grep -an '^#PACKAGES$' "$0" | head -n 1 | cut -d: -f1)
tail -n +$((at + 1)) "$0" > "$T/in.tar"
[ "$(sha256sum < "$T/in.tar" | cut -d' ' -f1)" = "@SUM@" ] || say "This file is not complete: download it again. Nothing was installed."
mkdir "$T/p"; tar -C "$T/p" -xf "$T/in.tar"; rm "$T/in.tar"
chmod 755 "$T" "$T/p"                       # apt reads the packages as its own user
# what the packages would refuse, asked before anything is installed: all of it goes in, or nothing
for c in "$T"/p/check-*; do [ ! -f "$c" ] || sh "$c" install || exit 1; done
# what is here already in this version or a newer one stays: a server updates its members' agents by itself, and an older
# file must not take that back (nor fail on it)
newer() {   # newer <installed> <in this file>: is the installed one at least as new?
    [ -n "$1" ] || return 1
    if [ $pm = apt ]; then dpkg --compare-versions "$1" ge "$2"
    else case "$(rpm --eval "%{lua:print(rpm.vercmp('$1', '$2'))}" 2>/dev/null)" in 0|1) ;; *) return 1 ;; esac; fi
}
if [ $pm = apt ]; then
    rm -f "$T"/p/*.rpm
    for f in "$T"/p/*.deb; do
        have=$(dpkg-query -W -f '${db:Status-Status} ${Version}' "$(dpkg-deb -f "$f" Package)" 2>/dev/null | sed -n 's/^installed //p')
        if newer "$have" "$(dpkg-deb -f "$f" Version)"; then rm -f "$f"; fi
    done
else
    rm -f "$T"/p/*.deb
    # the project's key, inside the file whose sum was checked above: the system's package tool refuses the packages without it
    [ ! -f "$T/p/twinax-rpm-key.asc" ] || rpm --import "$T/p/twinax-rpm-key.asc" || say "The key of the packages could not be added (rpm --import). Nothing was installed."
    for f in "$T"/p/*.rpm; do
        have=$(rpm -q --qf '%{VERSION}' "$(rpm -qp --qf '%{NAME}' "$f" 2>/dev/null)" 2>/dev/null) || have=
        if newer "$have" "$(rpm -qp --qf '%{VERSION}' "$f" 2>/dev/null)"; then rm -f "$f"; fi
    done
fi
set -- "$T"/p/*.deb "$T"/p/*.rpm
[ -f "$1" ] || [ -f "$2" ] || { echo "twinax lab: this version or a newer one is already installed (@WHAT@)."; exit 0; }
# another install at work (an agent just installed fetches its parts by itself) is waited for, ten minutes at most
export ZYPP_LOCK_TIMEOUT=600
case $pm in
    apt) DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 install -y "$T"/p/*.deb || { apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 install -y "$T"/p/*.deb; } ;;
    dnf) dnf install -y "$T"/p/*.rpm ;;
    zypper) zypper --non-interactive install --allow-unsigned-rpm "$T"/p/*.rpm ;;
esac
echo "twinax lab @VERSION@ is installed: @WHAT@. Open it from your applications menu."
exit 0
#PACKAGES

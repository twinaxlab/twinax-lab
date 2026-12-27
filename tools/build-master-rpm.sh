#!/bin/sh
# Build dist/twinax-master-<version>-1.noarch.rpm (Fedora, the RHEL family, openSUSE): the same files and the same
# maintainer scripts as the .deb (tools/build-master/: full review 12-06, A9), run by rpm's own steps.
# usage: build-master-rpm.sh          (DIST=<dir>: output folder; TWINAX_APP_BUILT=1: the app is already built)
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; E="$ROOT/twinax"; B="$ROOT/tools/build-master"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
V=$(python3 -c "import re; print(re.search(r'^VERSION = \"(.+)\"', open('$E/core.py').read(), re.M).group(1))")
A=$(python3 -c "import sys; sys.path.insert(0, '$E/agent'); import twinax_agent; print(twinax_agent.VERSION)")
P="$T/payload"
sh "$B/payload.sh" "$P" /usr/lib/systemd            # rpm distributions keep units in /usr/lib/systemd
# a scriptlet is the shared script with rpm's count turned into its word ($1: 1 = install, 2 = upgrade; 0 = removal)
body() { sed -e '1d' -e 's/%/%%/g' "$B/$1"; }
cat > "$T/twinax-master.spec" <<EOF
%global debug_package %{nil}
%global __strip /bin/true
%global _binaries_in_noarch_packages_terminate_build 0
%define _buildhost twinax
Name:           twinax-master
Version:        $V
Release:        1
Summary:        twinax lab master: the server and this host's own agent
License:        Apache-2.0 AND GPL-2.0-only AND BSD-2-Clause AND MIT
BuildArch:      noarch
Requires:       twinax-agent >= $A, (python3 >= 3.10 or python3.11 or python3.12 or python3.13 or python3.14), systemd, git-core, openssh-clients
Recommends:     dnsmasq, termshark, wireshark-cli, python3-asyncssh, (python3-pyyaml or python3-PyYAML)

%description
The twinax lab server on its own (no EVE-NG, Apache, PHP or MySQL) and a twinax-agent on port 8492 that the server pairs
by itself. It installs only on a machine without EVE-NG: its %%pre refuses one before anything of it is put in place.

%install
cp -a $P/. %{buildroot}/

%files
/usr/lib/twinax-master
%config(noreplace) /etc/systemd/system/twinax-agent.service.d/twinax-master.conf
/usr/lib/systemd/system/twinax-master-down.service
/usr/lib/systemd/system-sleep/twinax-master

%pre
set -- "\$( [ "\$1" = 1 ] && echo install || echo upgrade )"
$(body preinst)

%post
set -- configure
$(body postinst)

%preun
[ "\$1" = 0 ] || exit 0
set -- remove
$(body prerm)

%postun
$(body postrm)
EOF
DIST="${DIST:-$ROOT/dist}"
mkdir -p "$DIST"
rpmbuild -bb --quiet --define "_topdir $T/rpm" --define "_rpmdir $DIST" --define "_build_name_fmt %%{NAME}-%%{VERSION}-%%{RELEASE}.%%{ARCH}.rpm" "$T/twinax-master.spec"
echo "$DIST/twinax-master-$V-1.noarch.rpm"

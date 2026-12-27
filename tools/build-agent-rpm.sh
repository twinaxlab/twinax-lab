#!/bin/sh
# Build dist/twinax-agent-<version>-1.noarch.rpm (Fedora/RHEL/openSUSE members). Same files and install steps as the .deb.
#   tools/build-agent-rpm.sh                       -> from twinax/agent (the version in twinax_agent.py)
#   tools/build-agent-rpm.sh dist/twinax-agent_0.3.3_all.deb   -> repackage that tested .deb's files as an .rpm
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; A="$ROOT/twinax/agent"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
P="$T/payload"; mkdir -p "$P"
if [ -n "$1" ]; then
    dpkg-deb -x "$1" "$P"
    V=$(dpkg-deb -f "$1" Version)
else
    # the helpers built from twinax/native/console are of today's source, or no package (fault 37); not in the branch
    # above: a .deb that is repackaged keeps the helpers it was built and tested with
    python3 "$ROOT/tools/native-src-hash.py" check "$A/bin" x86_64/twinax-console x86_64/twinax-iol x86_64/twinax-units
    V=$(python3 -c "import sys; sys.path.insert(0, '$A'); import twinax_agent; print(twinax_agent.VERSION)")
    install -d "$P/usr/lib/twinax-agent" "$P/usr/sbin" "$P/lib/systemd/system" "$P/lib/systemd/system-sleep" "$P/usr/lib/sysctl.d"
    install -m 644 "$A"/*.py "$P/usr/lib/twinax-agent/"
    install -m 644 "$ROOT/tools/agent-needrestart.conf" "$P/usr/lib/twinax-agent/needrestart.conf"
    install -m 755 "$A/twinax-console-run" "$A/twinax-python" "$P/usr/lib/twinax-agent/"   # twinax-python: the newest python 3.10+ (A10)
    install -m 755 "$ROOT/tools/agent-selinux/twinax-selinux" "$P/usr/lib/twinax-agent/"            # SELinux labels (L9), run by %post
    install -D -m 644 "$ROOT/tools/agent-selinux/twinax_agent.cil" "$P/usr/lib/twinax-agent/selinux/twinax_agent.cil"
    [ -d "$A/bin" ] && cp -a "$A/bin" "$P/usr/lib/twinax-agent/"              # native helpers (tools/build-native.sh), one folder per processor type
    printf '#!/bin/sh\nexec /usr/lib/twinax-agent/twinax-python /usr/lib/twinax-agent/twinax_agent.py "$@"\n' > "$P/usr/sbin/twinax-agent"
    chmod 755 "$P/usr/sbin/twinax-agent"
    install -m 644 "$A"/systemd/*.service "$P/lib/systemd/system/"
    install -m 755 "$A/systemd/twinax-agent-sleep" "$P/lib/systemd/system-sleep/twinax-agent"
    install -m 644 "$A/sysctl/90-twinax.conf" "$P/usr/lib/sysctl.d/"
fi
rm -rf "$P/usr/lib/twinax-agent/bin/aarch64"; [ ! -f "$P/usr/lib/twinax-agent/bin/BUILD-MANIFEST.tsv" ] || sed -i '/^aarch64\//d' "$P/usr/lib/twinax-agent/bin/BUILD-MANIFEST.tsv"   # x86-64 only (owner, 12-05), a repackaged deb too
sh "$ROOT/tools/agent-docs.sh" "$P"     # the licence files and the check of what NOTICE names (a repackaged deb too)
# RPM distros keep units in /usr/lib/systemd/system (/lib is a symlink to /usr/lib there: owning both paths would clash)
mkdir -p "$P/usr/lib/systemd/system" "$P/usr/lib/systemd/system-sleep"; mv "$P"/lib/systemd/system/*.service "$P/usr/lib/systemd/system/"
mv "$P/lib/systemd/system-sleep/twinax-agent" "$P/usr/lib/systemd/system-sleep/"; rm -rf "$P/lib"
# the install step, run by %post and (after a rename) by %posttrans: record the system values we change (once), apply
# ours, (re)start the agent. In plain sh, never a python (a python3 older than 3.7 stopped the install here: review of the
# fixes 12-06, item 3a); the same steps as the .deb's postinst
cat > "$P/usr/lib/twinax-agent/rpm-post" <<'EOF'
#!/bin/sh
S=/var/lib/twinax-agent; CONF=/usr/lib/sysctl.d/90-twinax.conf
mkdir -p "$S"; chmod 700 "$S"
if [ ! -f "$S/restore.json" ]; then
    ( umask 077
      { printf '{"sysctl": {'; sep=
        T=$(printf '\t')
        for k in $(sed -n 's/^[[:space:]-]*\([A-Za-z0-9_.\/-]*\)[[:space:]]*=.*/\1/p' "$CONF"); do
            v=$(sysctl -n "$k" 2>/dev/null) || continue
            case "$v" in *'"'*|*\\*|*"
"*) continue ;; esac
            printf '%s"%s": "%s"' "$sep" "$k" "$(printf '%s' "$v" | sed "s/$T/\\\\t/g")"
            sep=", "
        done
        printf '}}\n'; } > "$S/restore.json.part" && mv -f "$S/restore.json.part" "$S/restore.json" )
fi
sysctl -q -p "$CONF" || true
# needrestart never restarts a twinax unit after a library update (A2), whether or not needrestart is installed yet
mkdir -p /etc/needrestart/conf.d && cp /usr/lib/twinax-agent/needrestart.conf /etc/needrestart/conf.d/twinax-agent.conf || true
# The ports live moves and tunnels need are opened by the agent at its start, which records only the rules it added; its
# cleanup at erase takes away those alone (an admin's own rule on the same port stays: audit 12-13, E1-05).
# SELinux on: the console recorder labelled as a program, or no container or IOL starts (L9); before its restart below
# (a module that did not load on an enforcing machine: everything else is still set up, then the install fails, saying so)
SEL=0; sh /usr/lib/twinax-agent/twinax-selinux install || SEL=1
systemctl daemon-reload || true
twinax-agent console-setup >/dev/null 2>&1 || true
systemctl enable twinax-console.service >/dev/null 2>&1 || true
systemctl restart twinax-console.service || true
systemctl enable twinax-agent.service || true
systemctl restart twinax-agent.service || true
systemctl enable --now twinax-agent-down.service || true
systemctl enable twinax-agent-deps.service >/dev/null 2>&1 || true      # what this machine needs, under its own names (deps.py)
systemctl start --no-block twinax-agent-deps.service || true
if [ "$SEL" = 1 ]; then
    echo "twinax-agent: the install did not finish: SELinux is enforcing here and the agent's SELinux module did not load (the reason is above), so containers and IOL devices cannot start. Fix that, then run: sh /usr/lib/twinax-agent/twinax-selinux install" >&2
    exit 1
fi
exit 0
EOF
chmod 755 "$P/usr/lib/twinax-agent/rpm-post"
cat > "$T/twinax-agent.spec" <<EOF
%global _binaries_in_noarch_packages_terminate_build 0
%global debug_package %{nil}
%global __strip /bin/true
%define _buildhost twinax
Name:           twinax-agent
Version:        $V
Release:        1
Summary:        twinax lab agent
License:        Apache-2.0 AND GPL-2.0-only AND BSD-2-Clause AND MIT
BuildArch:      noarch
# python 3.10+ under any name (RHEL 9's python3 is 3.9, beside python3.11/3.12): twinax-python runs the newest (A10)
Requires:       (python3 >= 3.10 or python3.11 or python3.12 or python3.13 or python3.14), iproute, openssl, systemd, /usr/sbin/sysctl, /usr/bin/ping
Recommends:     qemu-system-x86, zstd, rsync, crun, glibc(x86-32), libgcc(x86-32), libz.so.1

%description
Lends this machine's RAM, CPU and disk to a twinax lab server.
Add this machine by its IP in twinax lab > Machines, Add machine; nothing else is needed here.

What it keeps on this machine: the disks of the lab devices it runs and its copies of
the server's device images (/var/lib/twinax-agent), and their console records
(/var/lib/twinax-console). Removing the machine from its cluster deletes them; removing
this package keeps them (delete those two folders by hand to remove them too).

%install
cp -a $P/. %{buildroot}/

%files
/usr/lib/twinax-agent
/usr/sbin/twinax-agent
/usr/lib/systemd/system/twinax-agent.service
/usr/lib/systemd/system/twinax-agent-down.service
/usr/lib/systemd/system/twinax-agent-deps.service
/usr/lib/systemd/system/twinax-console.service
/usr/lib/systemd/system/twinax-console-hold.service
/usr/lib/systemd/system-sleep/twinax-agent
/usr/lib/sysctl.d/90-twinax.conf
/usr/share/doc/twinax-agent
EOF
# the scriptlets, word for word (a quoted here-document: nothing in them is expanded at build)
cat >> "$T/twinax-agent.spec" <<'EOF'

# Refused, with what to do, on a machine that is not x86-64 (owner, 12-05) or has no systemd (audit M-42, D-7): nothing installed.
%pre
case "$(uname -m)" in
    x86_64|amd64) ;;
    *) echo "twinax runs on x86-64 (Intel or AMD) machines: nothing was installed (this one is $(uname -m))." >&2
       exit 1 ;;
esac
if [ ! -d /run/systemd/system ]; then
echo "twinax-agent needs systemd, and this machine does not run it (no /run/systemd/system): nothing was installed." >&2
exit 1
fi

# Install and upgrade: the package's install step (rpm-post, shipped beside the agent; written by the build script).
%post
sh /usr/lib/twinax-agent/rpm-post

# Erase only ($1 = 0): say goodbye to the master (8 s max), stop. On upgrade the new %post already restarted it.
%preun
if [ "$1" = 0 ]; then
    timeout 8 twinax-agent leave >/dev/null 2>&1 || true
    systemctl disable --now twinax-agent-down.service twinax-agent.service twinax-agent-deps.service >/dev/null 2>&1 || true
    systemctl disable --now twinax-console.service twinax-console-hold.service >/dev/null 2>&1 || true
    timeout 60 twinax-agent cleanup >/dev/null 2>&1 || true
    sh /usr/lib/twinax-agent/twinax-selinux remove || true              # its SELinux labels go with it
fi
exit 0

# Erase only: put back every system value we changed. The agent's state (keys) stays in /var/lib/twinax-agent.
%postun
if [ "$1" = 0 ] && [ -f /var/lib/twinax-agent/restore.json ]; then
# the package's files are gone: any python3 here, with code any python3 runs. The record goes only once every value
# was put back, as the .deb's postrm (M94; final review 12-09, C24: here it went whatever sysctl said)
back=0
for py in python3 $(ls /usr/bin/python3.* /usr/local/bin/python3.* 2>/dev/null | grep -E '/python3\.[0-9]+$'); do
if "$py" - /var/lib/twinax-agent/restore.json <<'PY'
import json, subprocess, sys
bad = [k for k, v in json.load(open(sys.argv[1])).get("sysctl", {}).items()
       if subprocess.call(["sysctl", "-q", "-w", "{}={}".format(k, v)])]
sys.exit(1 if bad else 0)
PY
then back=1; break; fi
done
if [ "$back" = 1 ]; then
    rm -f /var/lib/twinax-agent/restore.json
else
    echo "twinax-agent: this machine's kernel settings were not all put back: their record is kept in /var/lib/twinax-agent/restore.json" >&2
fi
fi
if [ "$1" = 0 ]; then
    rm -rf /usr/lib/twinax-agent/__pycache__
    rm -f /etc/needrestart/conf.d/twinax-agent.conf; rmdir /etc/needrestart/conf.d /etc/needrestart 2>/dev/null || true
fi
systemctl daemon-reload || true
exit 0
EOF
OUT="${TWINAX_DIST:-$ROOT/dist}"                       # TWINAX_DIST: a test builds into a folder of its own (as the .deb)
rpmbuild -bb --quiet --define "_topdir $T/rpm" --define "_rpmdir $OUT" --define "_build_name_fmt %%{NAME}-%%{VERSION}-%%{RELEASE}.%%{ARCH}.rpm" "$T/twinax-agent.spec"
echo "$OUT/twinax-agent-$V-1.noarch.rpm"

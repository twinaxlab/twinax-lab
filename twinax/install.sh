#!/bin/bash
set -e
S=${S:-/tmp/twinax-src}          # deploy.sh unpacks here; the twinax-master package passes its own
O=/opt/twinax                     # the server's code
D=/var/lib/twinax/data            # its data (core.DATA) and backups (backup.DIR): the admin's, never removed here
B=/var/lib/twinax/backups
UNITS=/etc/systemd/system
# the doors' firewall rules this install opened (agent/host.py records them; the removal closes exactly those)
FW="$D/firewall.json"
fw() {   # open | close: TCP 80 and 443 where a host firewall (ufw, firewalld) is active (full review 12-06, A11)
    py - "$1" "$FW" "$O/agent" <<'PY' || echo "the firewall could not be set for ports 80 and 443 (said above)" >&2
import sys; sys.path.insert(0, sys.argv[3]); import host
host.TWINAX_PORTS = []                     # the agent package opens its own ports; these are the web doors only
if sys.argv[1] == "open":
    host.firewall_open(sys.argv[2], extra=[("80", "tcp"), ("443", "tcp")])
else:
    host.firewall_close(sys.argv[2]); host.note(sys.argv[2], lambda r: r.pop("firewall", None))
PY
}
# the newest python 3.10+ here (agent/twinax-python): the service, and every step below (full review 12-06, A10). Run
# through sh, never executed itself: the unpacked copy may sit on a noexec /tmp or have lost its x bit (review of the
# fixes 12-06, item 10a)
if [ "${1:-}" = --remove ]; then PYF="$O/twinax-python"; else PYF="$S/agent/twinax-python"; fi
py() { if [ -f "$PYF" ]; then sh "$PYF" "$@"; else python3 "$@"; fi; }
py -c 'import sys' || exit 1
# what an install put in a server folder (code, never data/, backups/ or www/brand, the admin's own): the removal's list.
code_out() {   # <folder>
    for f in "$S"/*.py "$1"/twinax.py "$1"/patches-*.py "$1"/sharepod.py "$1"/cables.py "$1"/scopes.py "$1"/taps.py "$1"/chat.py; do
        rm -f "$1/$(basename "$f")"
    done
    rm -rf "${1:?}.new"                        # the folder an install that was cut built the new code in (audit 9)
    rm -rf "$1"/__pycache__ "$1/twinax-python" "$1/naming.json" "$1/.first-install"
    for d in eveapi labyaml movein webfront devices agent bin bpf catalogue devtypes php; do rm -rf "${1:?}/$d"; done
    for e in "$S"/www/* "$1"/www/*; do [ "$(basename "$e")" = brand ] || rm -rf "$1/www/$(basename "$e")"; done
    rm -f "$1"/*.conf "$1"/*.orig "$1"/*.superseded
    rmdir "$1/www" "$1" 2>/dev/null || true
}
# --remove (the package's removal): what this script installs goes; data, backups and www/brand (the admin's own) stay
if [ "${1:-}" = --remove ]; then
    systemctl disable --now twinax 2>/dev/null || true
    [ ! -f "$FW" ] || [ ! -d "$O/agent" ] || fw close
    # the proxy set on the System page goes from apt or dnf and the login shells too: no page is left to take it out (Duet E-206)
    [ ! -f "$O/l6g_proxy.py" ] || (cd "$O" && python3 -B -c 'import l6g_proxy; l6g_proxy.apply("")' >/dev/null) ||
        echo "twinax lab: its proxy setting may still be in /etc/environment and the package manager's files" >&2
    rm -f $UNITS/twinax.service; systemctl daemon-reload 2>/dev/null || true
    code_out "$O"
    echo "twinax lab removed; your labs, images, data and backups stay in $(dirname "$D"): delete that folder by hand to remove them too"
    exit 0
fi
# a first install: no data yet, or a first install that was cut before its
# end (its mark is still there: a rerun is still a first install, so its first-boot setup still runs; second review
# 12-06, item 5)
FRESH=$([ -d $D ] && [ ! -e $O/.first-install ] && echo 0 || echo 1)
# This release is twinax on its own: it serves its pages, API and consoles itself (webfront), keeps its own accounts and
# images, and needs no Apache, PHP or MySQL. A machine that still has an EVE-NG install is left alone: nothing is touched there,
# and the install says so (integration review 12-06).
EVEROOT=${TWINAX_EVE_ROOT:-/opt/unetlab}
if [ -d "$EVEROOT/html" ]; then
  echo "This twinax release installs on a machine without EVE-NG; this machine has EVE-NG ($EVEROOT): nothing was changed." >&2
  exit 1
fi
# xterm.js, its css and the fit add-on ship in www/vendor/ (MIT, their texts beside them), checked against the committed
# SHA256SUMS before anything is installed: no CDN fetch at install, and a changed file stops the install (audit CB-39, M-40)
# the app must be in the copy: without it an update would leave the old page with none of its files (review of the
# fixes 12-06, item 11)
[ -f "$S/www/app/index.html" ] || { echo "the app is not built in $S/www/app (cd twinax/app && npm run build): nothing installed" >&2; exit 1; }
(cd $S/www/vendor && sha256sum -c --quiet SHA256SUMS) || { echo "www/vendor does not match its SHA256SUMS: nothing installed" >&2; exit 1; }
# the running service is stopped BEFORE its code is replaced (audit M-45: a start during an upgrade imported half-new code
# and failed with a TypeError); its devices run on, and it starts again below with the new code
systemctl stop twinax 2>/dev/null || true
# a step that fails below never leaves it stopped (review 6 r2, 8): the unit that is installed starts again
# and the copy of the code it was building goes: on a full disk it held the last free bytes (Duet V-13)
trap '[ -z "${REAL:-}" ] || rm -rf "$REAL.new"; [ ! -f $UNITS/twinax.service ] || systemctl start twinax 2>/dev/null || true' EXIT
# the labs move once to twinax's own folder (Part 8 step 3), before any code is replaced: a refused move (labs in both
# places, a restore still being finished) stops here and the release that runs keeps its labs where it reads them
py "$S/labswap.py" --move "$EVEROOT/labs" "${TWINAX_LABS:-/var/lib/twinax/labs}" || exit 1   # (core.LABS; a test's sandbox sets its own)
mkdir -p $O/www
[ "$FRESH" = 1 ] && touch $O/.first-install    # before data/: a cut between the two still reruns as a first install
mkdir -p $D/captures $B && chmod 700 $B
[ -e $D/id-seed ] || { printf 'twinax\n' > $D/id-seed.tmp && sync $D/id-seed.tmp && mv $D/id-seed.tmp $D/id-seed; } || exit 1   # what this server's device ids come from, kept for good (twinaxnames.id_seed): on disk whole, never empty
# [the code folder: begin] (tests/unit/test_install_cut.py runs the lines up to its end, cut at each command)
# The new code is built in $O.new, a copy of the code folder (what is not ours, www/brand, comes along), and takes the
# folder's place at the end by ONE exchange of the two: a kill or a power cut at any instant leaves the old code whole or
# the new whole, never a mix the service cannot import (audit 9). A folder that cannot be exchanged (a link, a mount point,
# a filesystem without it) is copied into in place, as before; the reason is said.
REAL=$O
rm -rf "$O.new"                               # left by an install that was cut
if py $S/codeswap.py --can "$O"; then
    cp -a "$O" "$O.new"; O=$O.new
fi
for f in $S/*.py; do
  install -m 755 "$f" $O/
done
install -m 755 $S/agent/twinax-python $O/twinax-python               # the unit's interpreter (twinax.service)
PYF=$O/twinax-python
# the service's packages and the device definitions devdefs.py reads (DEC-A 12-06: they were never installed, so an
# installed master failed at the first import of one); before the first-boot step below, which may import them
PKGS="eveapi labyaml movein webfront"
for p in $PKGS; do install -d $O/$p && install -m 644 $S/$p/*.py $O/$p/; done
install -d $O/devices && install -m 644 $S/devices/*.yaml $S/devices/tested.json $O/devices/
install -d $O/agent && install -m 644 $S/agent/*.py $O/agent/   # the master probes itself with the agent's code
# ...and that code looks for its native helpers beside it (agent/bin/<processor>): the master's probe said "no IOL, no
# containers" though the machine had them (audit M-57)
for d in $S/agent/bin/*/; do
  [ -d "$d" ] || continue                                          # no helper folder at all: nothing to copy (A1)
  m=$(basename "$d"); case $m in bpf|aarch64) continue;; esac      # x86-64 only (owner, 12-05), as the packages
  install -d $O/agent/bin/$m && install -m 755 "$d"* $O/agent/bin/$m/
done
for f in MUSL-COPYRIGHT BUILD-MANIFEST.tsv THIRD-PARTY-CRATES.txt VPCS-COPYING DYNAMIPS-COPYING DYNAMIPS-SOURCE.txt; do
  [ ! -f $S/agent/bin/$f ] || install -m 644 $S/agent/bin/$f $O/agent/bin/
done
[ ! -f $S/naming.json ] || install -m 644 $S/naming.json $O/
for d in $S/bin/*/; do                                             # native helpers, one folder per processor type
  [ -d "$d" ] || continue; [ "$(basename "$d")" = aarch64 ] && continue
  install -d $O/bin/$(basename "$d") && install -m 755 "$d"* $O/bin/$(basename "$d")/
done
for f in $S/bin/MUSL-COPYRIGHT $S/bin/BUILD-MANIFEST.tsv $S/bin/THIRD-PARTY-CRATES.txt; do [ ! -f "$f" ] || install -m 644 "$f" $O/bin/; done   # musl's licence (static helpers) and what each was built from
rm -rf $O/__pycache__
[ -f $S/cli/twinax ] && install -m 644 $S/cli/twinax $O/www/twinax-cli.py     # the command line, downloaded as "twinax"
cp -r $S/www/. $O/www/
# the app's hashed files of an earlier build go (full review 12-06, A18): only the ones this build does not have
if [ -d "$S/www/app/assets" ]; then                                # only against a built app's own list
  for f in $O/www/app/assets/*; do
    [ -e "$f" ] || continue; [ -e "$S/www/app/assets/$(basename "$f")" ] || rm -rf "$f"
  done
fi
[ -d $S/catalogue ] && mkdir -p $O/catalogue && install -m 644 $S/catalogue/*.json $O/catalogue/
[ -d $S/devtypes ] && mkdir -p $O/devtypes && install -m 644 $S/devtypes/*.json $O/devtypes/   # twinax's own device type files (shipped layer)
for r in $S/devtypes/recipes/*/; do [ -d "$r" ] && install -d $O/devtypes/recipes/$(basename $r) && install -m 644 $r* $O/devtypes/recipes/$(basename $r)/; done   # build recipes of the shipped service types (step 7)
# twinax's symbol sets, served by its own web front at /images/icons/ (webfront: www/images first). The folder holds
# exactly the repo's set: a gns3-* or twinax-* icon the repo no longer has is removed. The Affinity symbols were
# gns3-affinity-*.svg until 12-04 (now twinax-affinity-*, audit CB-18): each old name stays as a hard link to the renamed
# file, so labs that name the old file keep their pictures.
I=${ICONS:-$O/www/images/icons}
if [ -d $S/symbols ]; then
    install -d $I
    cp $S/symbols/*.svg $I/     # always: an icon of ours that changed (a notice added) is replaced; its old-name alias shares the file
    for f in $I/gns3-*.svg $I/twinax-*.svg; do
        [ -e "$f" ] || continue
        b=$(basename "$f"); [ -e "$S/symbols/$b" ] && continue
        case "$b" in gns3-affinity-*) [ -e "$S/symbols/twinax-affinity-${b#gns3-affinity-}" ] && continue;; esac
        rm -f "$f"
    done
    for n in $S/symbols/twinax-affinity-*.svg; do
        b=$(basename "$n"); [ -e "$I/$b" ] && { ln -f "$I/$b" "$I/gns3-affinity-${b#twinax-affinity-}" || true; }
    done
fi
# what this release no longer has goes: a module left from the last one is imported instead of its successor in another folder
for f in $O/*.py $O/agent/*.py $(for p in $PKGS; do echo "$O/$p/*.py"; done) $O/devices/*.yaml $O/devtypes/*.json $O/catalogue/*.json; do
    [ -e "$S/${f#"$O"/}" ] || rm -f "$f"
done
if [ "$O" != "$REAL" ]; then
    sync -f "$O" 2>/dev/null || sync          # the new code on the disk BEFORE the exchange makes it the code (a cut on XFS: E1-N2)
    py $S/codeswap.py "$O" "$REAL"
    rm -rf "$O"; O=$REAL                      # the old code is what is left at $O.new
fi
PYF=$O/twinax-python
# [the code folder: end]
# the service is installed and starts at boot right after its code, before the first-boot questions and every later step:
# a step that fails or is cut (Ctrl-C at a question, a lost terminal) cannot leave the code with no service (review 12-06)
install -m 644 $S/twinax.service $UNITS/twinax.service
systemctl daemon-reload; systemctl enable -q twinax
# first-boot setup (L6g): name, address, DNS, NTP, proxy, only on a first install and only where this machine's network is
# not set up yet (asks on a terminal, every answer pre-filled; DHCP on the wired cards without one); an existing setup is
# never touched, and an update never acts (it only writes the done mark)
# its failure is said at the end, never dropped: the settings stay pending for a run by hand, or for a first install that
# was cut (Codex part 3, E16)
py $O/l6g_firstboot.py --if-needed $([ "$FRESH" = 1 ] && echo --first-install) || FIRSTBOOT_FAILED=1
# browser terminal: xterm.js is served locally from www/vendor/ (shipped and checked at the top). termshark and tshark
# are the packages' recommendations, never installed from here (full review 12-06, A12)
# what a rollback kept aside for older code goes back before the newer code starts (stores.py; never fails the install).
# The running (older) service is stopped first: a device ready in between would make it write its format over the kept file.
systemctl stop twinax 2>/dev/null || true
echo "stores.py up: $(py $S/stores.py up --side master || echo "failed: the kept files stay beside their stores (see stores.py)")"
# the code and its unit on the disk itself before they run and the update is called done: a power cut within the next half
# minute left them empty on XFS, with nothing to say so (E1-N2)
sync -f $O $UNITS 2>/dev/null || sync
systemctl restart twinax
sleep 1; systemctl is-active twinax
fw open
# The web doors answer as twinax (its front says "Server: twinax"); another program on 80 or 443 is named and the install
# fails, instead of a master nobody can reach (full review 12-06, A11). TWINAX_DOORS: the tests' own doors.
py - ${TWINAX_DOORS:-http://127.0.0.1:80 https://127.0.0.1:443} <<'PY'
import os, re, shutil, ssl, subprocess, sys, time, urllib.error, urllib.request
ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE   # its own certificate
for k in [k for k in os.environ if k.lower() in ("http_proxy", "https_proxy", "all_proxy")]:
    del os.environ[k]                                   # its own doors are reached directly, never through a proxy
bad = []
for url in sys.argv[1:]:
    end, got = time.monotonic() + float(os.environ.get("TWINAX_DOOR_WAIT", "60")), None
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url + "/firstrun", timeout=5, context=ctx if url.startswith("https") else None) as r:
                got = r.headers.get("Server", "")
        except urllib.error.HTTPError as e:
            got = e.headers.get("Server", "")
        except Exception:
            got = None
        if got and got.split()[0].split("/")[0] == "twinax":      # "twinax " (its front: server_version, empty sys_version)
            break
        time.sleep(1)
    else:
        port = url.rsplit(":", 1)[-1]
        who = ""
        if shutil.which("ss"):
            out = subprocess.run(["ss", "-Hltnp", f"sport = :{port}"], capture_output=True, text=True).stdout
            who = ", ".join(sorted(set(re.findall(r'\(\("([^"]+)"', out))))
        bad.append(f"port {port}: " + (f"held by {who}" if who else f"another program answers ({got})" if got else "nothing answers"))
if bad:
    print("twinax lab is installed but its web doors are not its own: " + "; ".join(bad) +
          # a deb left half-configured (iF) by this exit is finished by dpkg itself, which runs this check again (Duet AE:LIVE-08)
          ". Stop that program (or move it to another port), then finish the install: dpkg --configure -a (deb), "
          "or systemctl restart twinax (rpm, tar)", file=sys.stderr)
    sys.exit(1)
PY
rm -f $O/.first-install                    # the first install reached its end
if [ "${FIRSTBOOT_FAILED:-0}" = 1 ]; then
  echo "twinax lab is installed, but this machine's network settings were written and NOT applied: the line above says how" >&2
  echo "to run the setup again or take them back (an update of twinax leaves the network as it is)" >&2
fi
# A fresh install's account is admin / twinax, made by the service itself at its first start when it has no accounts yet
# (core: accounts.add(..., pristine=True)); the sign-in page names it and the app asks for a new password at first sign-in.

#!/bin/bash
# Build the one twinax QEMU (x86_64 softmmu + qemu-img/qemu-nbd) inside an Ubuntu 22.04 container, so it runs on the oldest glibc
# in the cluster (2.35). Shared libs it needs (except libc) are bundled under <prefix>/lib and found through RPATH $ORIGIN/../lib.
# QEMU is GPL-2.0, GnuTLS and most bundled libraries LGPL: the archive is conveyed to members, so it carries every licence text
# and a per-library manifest (share/doc/twinax-qemu/), and the complete corresponding source is written beside it (audit CB-04,
# LG-06, R-6). twinax's own Apache tree never contains these binaries.
#   build-twinax-qemu.sh [version] -> $OUT/twinax-qemu-<version>-<build>.tar.xz          (extract to /opt/twinax-qemu/<version>)
#                                   $OUT/twinax-qemu-<version>-<build>.sources/       (QEMU + GnuTLS tarballs, patches, this
#                                       script, the Debian source of every bundled library, MANIFEST.tsv, BUILD-INFO, SHA256SUMS)
# Env: OUT (default /opt/twinax-qemu-build), GV (GnuTLS version), NV (Nettle version, which GnuTLS 3.8.10+ needs at >= 3.10), BUILD (build tag, shown by "qemu-system-x86_64 --version" and in
# the file name, so a rebuilt archive never takes the old one's name), JOBS, DEB_SOURCES=0 (skip the Debian sources: then the
# archive is for the owner's own machines only), CHECK_ONLY=1 (fetch, verify and check the patches, then stop: no container).
# Sources are verified against the pinned SHA-256 below (fail on mismatch; a version with no pin is refused). The pins were
# taken after checking each tarball's upstream GPG signature (QEMU: Michael Roth, CEAC C9E1 5534 EBAB B82D 3FA0 3353 C9CE F108
# B584; GnuTLS: Alexander Sosedkin A6AB 53A0 1D23 7A94 F9EE C4D0 4127 48A4 0AFC C2FB and Zoltan Fridrich 5D46 CB0F 7634 05A7
# 0535 56F4 7A75 A648 B3F9 220C; Nettle: Niels Möller 343C 2FF0 FBEE 5EC2 EDBE F399 F359 9FF8 28C6 7298), 2026-12-04.
# (The archive built before 2026-12-04 held GnuTLS 3.8.3, not the 3.8.12 this script named: its cache file "gnutls.tar.xz" was
# reused for any version, audit CB-14.) Add a pin the same way for a new version.
# Security fixes (tools/qemu-patches/*.patch): each is applied unless the source already has it (checked by a reverse dry run).
#   CVE-2026-48914 (virtio-blk SCSI request heap overflow, OSV https://api.osv.dev/v1/vulns/CVE-2026-48914): upstream fix
#   "virtio-blk: add missing VIRTIO_BLK_T_SCSI_CMD size check" (qemu-devel 2026-05-26). QEMU 10.2.4 (2026-06-26) contains it;
#   the build fails if the fixed check is missing from the source it compiles.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
V="${1:-10.2.4}"
GV="${GV:-3.8.12}"
NV="${NV:-3.10.2}"
B="${BUILD:-twinax1}"
OUT="${OUT:-/opt/twinax-qemu-build}"
JOBS="${JOBS:-4}"
# ubuntu:22.04, multi-arch index digest pinned 2026-12-04: the same builder every time; change it on purpose only
IMAGE="docker.io/library/ubuntu:22.04@sha256:b000e69a50ff940390233025e7a337fb8469b509e2334fa4d018ac30f3e18cdb"
declare -A SHA=(
  [qemu-10.2.4.tar.xz]=821b545b92f165e57dddccac5077d76d4d436a226595b8813ad59306bbfd0746
  [gnutls-3.8.12.tar.xz]=a7b341421bfd459acf7a374ca4af3b9e06608dcd7bd792b2bf470bea012b8e51
  [nettle-3.10.2.tar.gz]=fe9ff51cb1f2abb5e65a6b8c10a92da0ab5ab6eaf26e7fc2b675c45f1fb519b5
)
QT="qemu-$V.tar.xz"; GT="gnutls-$GV.tar.xz"; NT="nettle-$NV.tar.gz"
case "$V$GV$NV$B" in *[!0-9A-Za-z.]*) echo "bad version or build tag" >&2; exit 2;; esac
for t in "$QT" "$GT" "$NT"; do
  [ -n "${SHA[$t]:-}" ] || { echo "no pinned SHA-256 for $t: check its upstream signature, then add it to SHA in $0" >&2; exit 2; }
done
NAME="twinax-qemu-$V-$B"
SRC="$OUT/$NAME.sources"
mkdir -p "$OUT/cache" "$OUT/work"
# version-bound cache names: a cached tarball is only ever reused for its own version, and is checked again on every run
fetch() {
  local f=$1 url=$2
  [ -f "$OUT/cache/$f" ] || { curl -fsSL -o "$OUT/cache/$f.part" "$url" && mv "$OUT/cache/$f.part" "$OUT/cache/$f"; }
  if ! echo "${SHA[$f]}  $OUT/cache/$f" | sha256sum -c --quiet - >/dev/null 2>&1; then
    echo "SHA-256 mismatch for $OUT/cache/$f (expected ${SHA[$f]}): removed, nothing built" >&2
    rm -f "$OUT/cache/$f"; exit 3
  fi
}
fetch "$NT" "https://ftp.gnu.org/gnu/nettle/$NT"
fetch "$GT" "https://www.gnupg.org/ftp/gcrypt/gnutls/v${GV%.*}/$GT"
fetch "$QT" "https://download.qemu.org/$QT"
rm -rf "$SRC" && mkdir -p "$SRC/patches"
cp "$OUT/cache/$QT" "$OUT/cache/$GT" "$OUT/cache/$NT" "$SRC/"
cp "$HERE/build-twinax-qemu.sh" "$SRC/"
cp "$HERE"/qemu-patches/*.patch "$SRC/patches/" 2>/dev/null || true
if [ -n "${CHECK_ONLY:-}" ]; then
  echo "sources verified: $QT $GT $NT; patches: $(ls "$SRC/patches" | wc -l)"; exit 0
fi
ENGINE=$(command -v podman || command -v docker || true)
[ -n "$ENGINE" ] || { echo "podman or docker is needed" >&2; exit 4; }
cat > "$OUT/inner.sh" <<'EOS'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
sed -i 's/^# deb-src /deb-src /' /etc/apt/sources.list        # for the Debian source of each bundled library
apt-get update -qq
# every package at the archive's current version: the bundled libraries carry the latest security fixes, and their exact
# source is still in the archive for apt-get source below
apt-get upgrade -y -qq >/dev/null
apt-get install -y -qq build-essential ninja-build python3 python3-venv python3-pip pkg-config curl xz-utils flex bison file \
  libglib2.0-dev libpixman-1-dev zlib1g-dev libgnutls28-dev libslirp-dev libcap-ng-dev libattr1-dev libaio-dev \
  libzstd-dev libbz2-dev liblzo2-dev libsnappy-dev libnfs-dev libssh-dev libfdt-dev patchelf dpkg-dev \
  nettle-dev libunistring-dev libtasn1-6-dev libidn2-dev >/dev/null
pip3 install -q tomli 2>/dev/null || true
S=/src; cd /build
# Ubuntu 22.04 ships gnutls 3.7.3; QEMU 10.2 needs >= 3.7.5, so build a newer one (bundled with the result), on the Nettle it
# needs (Ubuntu's is 3.7.3; GnuTLS 3.8.12 needs 3.10)
export PKG_CONFIG_PATH=/opt/gt/lib/pkgconfig LD_LIBRARY_PATH=/opt/gt/lib
rm -rf nt && mkdir nt && tar -xf "$S/nettle-$NV.tar.gz" -C nt --strip-components=1
(cd nt && ./configure --prefix=/opt/gt --libdir=/opt/gt/lib --disable-documentation --disable-openssl >/dev/null && make -j"$JOBS" >/dev/null && make install >/dev/null)
rm -rf gt && mkdir gt && tar -xf "$S/gnutls-$GV.tar.xz" -C gt --strip-components=1
(cd gt && ./configure --prefix=/opt/gt --disable-doc --disable-tests --disable-tools --disable-guile --disable-libdane \
   --without-p11-kit --without-tpm --without-tpm2 --disable-cxx --with-included-unistring=no >/dev/null && make -j"$JOBS" >/dev/null && make install >/dev/null)
rm -rf src && mkdir src && tar -xf "$S/qemu-$V.tar.xz" -C src --strip-components=1
cd src
: > /build/patches.log
for p in "$S"/patches/*.patch; do
  [ -f "$p" ] || continue
  if patch -p1 -R --dry-run -s -f < "$p" >/dev/null 2>&1; then echo "already in the source: $(basename "$p")" >> /build/patches.log
  else patch -p1 -s -f < "$p"; echo "applied: $(basename "$p")" >> /build/patches.log; fi
done
grep -q 'in_sg\[elem->in_num - 2\]\.iov_len != sizeof(\*scsi)' hw/block/virtio-blk.c || { echo "CVE-2026-48914 fix missing" >&2; exit 5; }
./configure --prefix=/opt/twinax-qemu/$V --target-list=x86_64-softmmu --disable-docs --disable-user --disable-gtk --disable-sdl \
  --disable-opengl --disable-spice --disable-xen --disable-curses --disable-rbd --disable-glusterfs --disable-libusb \
  --disable-usb-redir --disable-smartcard --disable-capstone --disable-werror --enable-kvm --enable-vnc --enable-gnutls \
  --enable-slirp --enable-linux-aio --enable-tools --with-pkgversion="$B" --extra-ldflags='-Wl,-rpath,$ORIGIN/../lib'
make -j"$JOBS"
rm -rf /stage && make install DESTDIR=/stage
P=/stage/opt/twinax-qemu/$V; D="$P/share/doc/twinax-qemu"; Q="$P/share/qemu"
mkdir -p "$P/lib" "$D/licenses/qemu" "$D/licenses/gnutls" "$D/licenses/nettle"
# firmware: only what an x86_64 machine loads; the others (ARM, RISC-V, PowerPC, SPARC, s390, HPPA, LoongArch, Alpha, BMC
# boot ROMs) are dropped. Their sources stay inside QEMU's own source tarball beside the archive.
: > /build/removed.txt
for f in "$Q"/* "$Q"/firmware/*; do
  [ -f "$f" ] || continue
  case "${f#$Q/}" in
    bios*.bin|edk2-x86_64-*|edk2-i386-*|edk2-licenses.txt|efi-*.rom|pxe-*.rom|vgabios*.bin|kvmvapic.bin|linuxboot*.bin|\
    multiboot*.bin|pvh.bin|qboot.rom|trace-events-all|firmware/*-edk2-x86_64*.json|firmware/*-edk2-i386*.json) ;;
    *) echo "share/qemu/${f#$Q/}" >> /build/removed.txt; rm -f "$f";;
  esac
done
[ -d "$Q/dtb" ] && { find "$Q/dtb" -type f | sed "s#^$Q#share/qemu#" >> /build/removed.txt; rm -rf "$Q/dtb"; }
cp COPYING COPYING.LIB LICENSE "$D/licenses/qemu/"
cp /build/gt/COPYING /build/gt/COPYING.LESSERv2 /build/gt/AUTHORS "$D/licenses/gnutls/"
cp /build/nt/COPYINGv2 /build/nt/COPYINGv3 /build/nt/COPYING.LESSERv3 /build/nt/AUTHORS "$D/licenses/nettle/"
# the bundled libraries: copied next to the binaries, each with its package, version, Debian source and copyright file
printf 'file\tsha256\tpackage\tversion\tsource_package\tsource_version\tlicence_file\n' > "$D/MANIFEST.tsv"
: > /build/srcpkgs
own() {   # dpkg owner of a library path; Ubuntu 22.04 is usr-merged, dpkg may know it under /lib or /usr/lib
  local p r; r=$(readlink -f "$1")
  for p in "$1" "$r" "${r#/usr}" "/usr$r"; do dpkg -S "$p" 2>/dev/null | head -1 | cut -d: -f1 && return 0; done; return 1
}
for b in "$P"/bin/* "$P"/libexec/*; do
  [ -f "$b" ] && [ -x "$b" ] || continue
  file "$b" | grep -q ELF || continue
  ldd "$b" | awk '/=>/ {print $3}' | grep -Ev '/(libc|libm|libdl|libpthread|librt|libresolv|libutil|ld-linux[^/]*)\.so' | sort -u | while read -r l; do
    n=$(basename "$l"); [ -f "$P/lib/$n" ] && continue
    cp -L "$l" "$P/lib/$n"
    if [ "${l#/opt/gt/}" != "$l" ]; then
      case "$n" in libnettle*|libhogweed*) w=nettle; wv=$NV;; *) w=gnutls; wv=$GV;; esac
      printf '%s\t%s\t%s\t%s\t-\t-\tlicenses/%s/\n' "lib/$n" "$(sha256sum "$P/lib/$n" | cut -c1-64)" "$w" "$wv" "$w" >> "$D/MANIFEST.tsv"
      continue
    fi
    pkg=$(own "$l") || { echo "no package owns $l" >&2; exit 6; }
    ver=$(dpkg-query -W -f='${Version}' "$pkg"); sp=$(dpkg-query -W -f='${source:Package}' "$pkg"); sv=$(dpkg-query -W -f='${source:Version}' "$pkg")
    base=${pkg%%:*}; mkdir -p "$D/licenses/$base"; cp "/usr/share/doc/$base/copyright" "$D/licenses/$base/copyright"
    printf '%s\t%s\t%s\t%s\t%s\t%s\tlicenses/%s/copyright\n' "lib/$n" "$(sha256sum "$P/lib/$n" | cut -c1-64)" "$pkg" "$ver" "$sp" "$sv" "$base" >> "$D/MANIFEST.tsv"
    echo "$sp=$sv" >> /build/srcpkgs
  done
  patchelf --set-rpath '$ORIGIN/../lib' "$b"
done
for l in "$P"/lib/*.so*; do patchelf --set-rpath '$ORIGIN' "$l" 2>/dev/null || true; done
{ echo "twinax QEMU $V, build $B ($(date -u +%Y-%m-%dT%H:%MZ))"
  echo "builder image: $IMAGE"
  echo "sources: qemu-$V.tar.xz $QSHA; gnutls-$GV.tar.xz $GSHA; nettle-$NV.tar.gz $NSHA (beside the archive: $NAME.sources/)"
  echo "patches:"; sed 's/^/  /' /build/patches.log
  echo "firmware for other architectures removed:"; sed 's/^/  /' /build/removed.txt
  echo "bundled libraries: MANIFEST.tsv (package, version, Debian source, licence file); licence texts: licenses/"
} > "$D/BUILD-INFO"
"$P/bin/qemu-system-x86_64" --version | head -1 | grep -q "$V ($B)"
tar -C /stage/opt/twinax-qemu -cJf "/out/$NAME.tar.xz" "$V"
O="/out/$NAME.sources"
cp "$D/MANIFEST.tsv" "$D/BUILD-INFO" "$O/"
if [ "${DEB_SOURCES:-1}" != 0 ]; then
  mkdir -p "$O/debian" && cd "$O/debian"
  sort -u /build/srcpkgs | while read -r s; do apt-get source -qq --download-only "$s" >/dev/null 2>&1 || { echo "no source for $s" >&2; exit 7; }; done
fi
cd "$O" && find . -type f ! -name SHA256SUMS | sort | xargs sha256sum > SHA256SUMS
EOS
# the container gets only the verified sources and the patches, read-only; it fetches its own build tools from Ubuntu
nice -n 19 "$ENGINE" run --rm -e V="$V" -e GV="$GV" -e NV="$NV" -e B="$B" -e JOBS="$JOBS" -e NAME="$NAME" -e IMAGE="$IMAGE" \
  -e DEB_SOURCES="${DEB_SOURCES:-1}" -e QSHA="${SHA[$QT]}" -e GSHA="${SHA[$GT]}" -e NSHA="${SHA[$NT]}" \
  -v "$OUT":/out:Z -v "$OUT/work":/build:Z -v "$SRC":/src:ro,Z -v "$OUT/inner.sh":/inner.sh:ro,Z \
  "$IMAGE" bash /inner.sh
(cd "$OUT" && sha256sum "$NAME.tar.xz" > "$NAME.tar.xz.sha256")
ls -l "$OUT/$NAME.tar.xz"; du -sh "$SRC"

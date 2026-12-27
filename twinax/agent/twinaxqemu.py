"""The one twinax QEMU of the cluster: built once (tools/build-twinax-qemu.sh, glibc 2.35 so it runs on every member), fetched from the
master like an image, unpacked to <root>/<version> and made current by the symlink <root>/current. The agent and the launcher call
`bin(name)`: the twinax build when it is installed, else the distro's own binary (so a member that never got it keeps working).
Devices already running keep the binary they started with; new starts use the current one. QEMU is GPL-2.0: it is installed on
the host, it is not part of twinax's Apache tree."""
import json, os, re, shutil, subprocess, tarfile

ROOT = os.environ.get("TWINAX_QEMU_ROOT", "/opt/twinax-qemu")
VER_OK = re.compile(r"^\d+\.\d+\.\d+$")


RHEL_KVM = "/usr/libexec/qemu-kvm"     # RHEL, Rocky, Alma, CentOS Stream: their QEMU for the host's own processor type


def bin(name):
    """twinax's own QEMU when installed, else the distribution's: `qemu-system-<this machine's type>` on its PATH, or RHEL's
    qemu-kvm under its own name (audit M-21: on a minimal RHEL-family member no QEMU was found before twinax's was pushed)."""
    p = os.path.join(ROOT, "current", "bin", name)
    if os.access(p, os.X_OK):
        return p
    import platform, shutil
    if name == f"qemu-system-{platform.machine()}" and not shutil.which(name) and os.access(RHEL_KVM, os.X_OK):
        return RHEL_KVM
    return name


def current():
    """The installed twinax QEMU version, or None."""
    try:
        v = os.path.basename(os.readlink(os.path.join(ROOT, "current")))
    except OSError:
        return None
    return v if VER_OK.match(v) and os.access(os.path.join(ROOT, v, "bin", "qemu-system-x86_64"), os.X_OK) else None


def install(version, tarball, run=subprocess.run):
    """Unpack `tarball` (already checked against the master's sha256) to <root>/<version>, run it once, then switch `current`.
    Raises on any problem and leaves the old version in place. Members of the tar must stay inside <version>/."""
    if not VER_OK.match(version or ""):
        raise ValueError("bad version")
    os.makedirs(ROOT, exist_ok=True)
    final, tmp = os.path.join(ROOT, version), os.path.join(ROOT, f".{version}.new")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    try:
        with tarfile.open(tarball, "r:xz") as t:
            for m in t.getmembers():
                n = os.path.normpath(m.name)
                if n.startswith("..") or os.path.isabs(n) or n.split(os.sep)[0] != version or not (m.isreg() or m.isdir() or m.issym()):
                    raise ValueError(f"unexpected tar member {m.name!r}")
                if m.issym() and (os.path.isabs(m.linkname) or os.path.normpath(os.path.join(os.path.dirname(n), m.linkname)).startswith("..")):
                    raise ValueError(f"unexpected link {m.name!r}")
            t.extractall(tmp)
        probe = run([os.path.join(tmp, version, "bin", "qemu-system-x86_64"), "--version"], capture_output=True, text=True, timeout=30)
        if probe.returncode != 0 or version not in (probe.stdout or ""):
            raise RuntimeError("the new QEMU does not run here: " + ((probe.stderr or probe.stdout or "")[-200:]))
        if os.path.isdir(final):
            shutil.rmtree(final)
        os.sync()                                    # hundreds of files: all on the disk before the folder has its name (Duet A-206)
        os.replace(os.path.join(tmp, version), final)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    link = os.path.join(ROOT, ".current.new")
    try:
        os.remove(link)
    except OSError:
        pass
    os.symlink(version, link)
    os.replace(link, os.path.join(ROOT, "current"))            # atomic: a start sees the old or the new, never neither
    return final

"""UEFI firmware and the Windows driver disk for QEMU devices whose definition asks for them, on any node.

A definition names its firmware the way imported templates do (`-drive if=pflash,...,file=OVMF_CODE.fd`, `-bios OVMF.fd`,
`OVMF_VARS-1024x768.fd`) and its Windows driver floppy as `/opt/qemu/share/qemu/virtio-win-drivers.img`. None of those
files exists on a twinax node. They are replaced here, by what this machine has (caps), in one code path:

- UEFI: the firmware QEMU itself describes (the QEMU firmware descriptor files, docs/interop/firmware.json: twinax QEMU's
  own share/qemu/firmware first, it ships edk2 for x86_64 and i386; then /etc/qemu/firmware and /usr/share/qemu/firmware,
  where the distros' OVMF/AAVMF/edk2 packages put theirs), else the distros' known file pairs. The code is read-only; the
  variable store is the device's own copy (`uefi-vars.fd` in its run folder), made from the template once, so boot
  entries and settings survive a restart.
- The driver disk: the virtio-win driver ISO (BSD-3-Clause drivers, from the virtio-win project), a distro package's copy
  or the one the master keeps and serves like an image (l6g_fwstore). It is attached as a read-only CD on the IDE bus,
  which Windows setup reads with no driver of its own ("Load driver"); the old 1.44 MB floppy cannot hold today's drivers.

    pick(arch, machine, secure) -> {"code", "vars", ...} | None
    rewrite(tokens, arch, workdir, fw, drivers) -> (tokens, extra, notes)    raises Missing (a sentence)
    caps() -> {"uefi": [arches], "virtio_win": bool}
"""
import fnmatch, glob, json, os, re, shlex, shutil

TWINAX_QEMU_ROOT = os.environ.get("TWINAX_QEMU_ROOT", "/opt/twinax-qemu")
SYSTEM_DIRS = ("/etc/qemu/firmware", "/usr/share/qemu/firmware")
# The distros' file pairs (code, variable template), for a machine whose package installed no descriptor.
KNOWN = {
    "x86_64": [("/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_VARS_4M.fd"),          # Debian, Ubuntu
               ("/usr/share/OVMF/OVMF_CODE.fd", "/usr/share/OVMF/OVMF_VARS.fd"),                # Debian (old), Fedora (link)
               ("/usr/share/edk2/ovmf/OVMF_CODE.fd", "/usr/share/edk2/ovmf/OVMF_VARS.fd"),      # Fedora, RHEL family
               ("/usr/share/edk2/x64/OVMF_CODE.4m.fd", "/usr/share/edk2/x64/OVMF_VARS.4m.fd"),  # Arch
               ("/usr/share/qemu/ovmf-x86_64-code.bin", "/usr/share/qemu/ovmf-x86_64-vars.bin")],   # openSUSE
    "aarch64": [("/usr/share/AAVMF/AAVMF_CODE.fd", "/usr/share/AAVMF/AAVMF_VARS.fd"),           # Debian, Ubuntu
                ("/usr/share/edk2/aarch64/QEMU_EFI-pflash.raw", "/usr/share/edk2/aarch64/vars-template-pflash.raw"),
                ("/usr/share/qemu/aavmf-aarch64-code.bin", "/usr/share/qemu/aavmf-aarch64-vars.bin")],
}
DRIVER_ISOS = ("/usr/share/virtio-win/virtio-win.iso",          # Fedora/RHEL package virtio-win
               "/usr/share/virtio/virtio-win.iso")              # Arch (AUR virtio-win)
CACHE_ROOT = os.environ.get("TWINAX_IMAGE_CACHE", "/var/lib/twinax-agent/images")
DRIVER_IMAGE, DRIVER_FILE = "virtio-win", "virtio-win.iso"      # kind "firmware" in the image cache (served by the master)
VARS_NAME = "uefi-vars.fd"

FW_NAME = re.compile(r"(?:^|/)(?:OVMF|AAVMF|QEMU_EFI|edk2-)[A-Za-z0-9_.\-]*\.(?:fd|bin|raw)$", re.I)
DRV_NAME = re.compile(r"(?:^|/)virtio-win[A-Za-z0-9_.\-]*\.(?:img|vfd|iso)$", re.I)


class Missing(Exception):
    """What this machine lacks for the device, in one sentence."""


def _drive_file(value):
    m = re.search(r"(?:^|,)file=(\"[^\"]*\"|[^,]*)", value)
    return m.group(1).strip('"') if m else ""


def wants(options):
    """What a definition's QEMU options ask for: {"uefi", "secure", "drivers"} (booleans)."""
    text = options if isinstance(options, str) else " ".join(options or [])
    words = re.split(r"[\s,=\"]+", text)
    fw = [w for w in words if FW_NAME.search(w)]
    return {"uefi": bool(fw), "secure": any(re.search(r"secboot|secure", w, re.I) for w in fw),
            "drivers": any(DRV_NAME.search(w) for w in words)}


def keep_firmware(stored, definition):
    """A node's own options that name no firmware get the firmware options of its definition (audit 12-13, D1-01: an
    NX-OS 9000v made before the definition gained `-bios OVMF.fd` kept its old string and never booted). Any other
    choice in the node's string stays; a string that already names firmware is left as it is."""
    stored, definition = str(stored or ""), str(definition or "")
    if not wants(definition)["uefi"] or wants(stored)["uefi"]:
        return stored
    try:
        t = shlex.split(definition)
    except ValueError:
        return stored
    add = [x for i in range(len(t) - 1) if t[i].startswith("-") and wants(t[i + 1])["uefi"] for x in (t[i], t[i + 1])]
    return " ".join([stored] * bool(stored.strip()) + [shlex.quote(x) for x in add])


# ------------------------------------------------------------------ which firmware this machine has
def descriptor_dirs(nq_root=None):
    nq = os.path.join(nq_root or TWINAX_QEMU_ROOT, "current", "share", "qemu", "firmware")
    return (nq,) + SYSTEM_DIRS


def descriptors(dirs=None, own_first=True):
    """Every usable UEFI flash firmware the descriptor files name. twinax QEMU's own come first (`own_first`, the first
    folder): every node then gives a device the same firmware, and a live move needs the same flash on both sides. The
    system's follow in QEMU's order: a file name in an earlier folder hides the same name in a later one, then by file
    name (their number prefix is their priority)."""
    dirs = list(dirs or descriptor_dirs())
    groups = [dirs[:1], dirs[1:]] if own_first else [dirs]
    order = []
    for group in groups:
        seen = {}
        for d in group:
            for p in sorted(glob.glob(os.path.join(d, "*.json"))):
                seen.setdefault(os.path.basename(p), p)
        order += [seen[n] for n in sorted(seen)]
    out = []
    for path in order:
        try:
            with open(path) as f:
                doc = json.load(f)
            m = doc["mapping"]
            if "uefi" not in doc.get("interface-types", []) or m.get("device") != "flash":
                continue
            code, tmpl = m["executable"], m.get("nvram-template") or {}
            if not os.path.isfile(code["filename"]) or (tmpl and not os.path.isfile(tmpl["filename"])):
                continue
            for t in doc.get("targets") or []:
                out.append({"code": code["filename"], "code_format": code.get("format", "raw"),
                            "vars": tmpl.get("filename"), "vars_format": tmpl.get("format", "raw"),
                            "arch": t.get("architecture"), "machines": t.get("machines") or ["*"],
                            "features": set(doc.get("features") or []), "from": path})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue                                            # a broken descriptor is the package's problem, never a start's
    return out


def _machine_glob(machine):
    """The name a descriptor's `machines` globs match: an alias as the concrete family it stands for."""
    m = (machine or "").strip()
    return {"pc": "pc-i440fx-x", "q35": "pc-q35-x"}.get(m, m)


def pick(arch, machine=None, secure=False, descs=None, known=None, exists=os.path.isfile):
    """The firmware for a device: {"code", "code_format", "vars", "vars_format", "secure", "smm"} or None."""
    descs = descriptors() if descs is None else descs
    mach = _machine_glob(machine)
    fit = [d for d in descs if d["arch"] == arch and (not mach or any(fnmatch.fnmatch(m, g) for g in d["machines"]
                                                                       for m in (mach, mach + "-x")))]
    if secure:
        fit = [d for d in fit if "secure-boot" in d["features"]]
    else:                                                   # plain UEFI first: no keys enrolled, no SMM the machine must give
        fit = [d for d in fit if "enrolled-keys" not in d["features"]]
        fit.sort(key=lambda d: ("secure-boot" in d["features"], "requires-smm" in d["features"]))
    for d in fit:
        if d["vars"]:
            return {"code": d["code"], "code_format": d["code_format"], "vars": d["vars"], "vars_format": d["vars_format"],
                    "secure": "secure-boot" in d["features"], "smm": "requires-smm" in d["features"]}
    if secure:
        return None                                         # a plain pair would not do what the device asks
    for code, tmpl in (KNOWN if known is None else known).get(arch, []):
        if exists(code) and exists(tmpl):
            return {"code": code, "code_format": "raw", "vars": tmpl, "vars_format": "raw", "secure": False, "smm": False}
    return None


def driver_iso(cache_root=None, paths=DRIVER_ISOS, exists=os.path.isfile):
    """The Windows driver ISO on this machine: a distro package's, else the copy fetched from the master. None if neither."""
    for p in paths:
        if exists(p):
            return p
    p = os.path.join(cache_root or CACHE_ROOT, "firmware", DRIVER_IMAGE, DRIVER_FILE)
    return p if exists(p) else None


def caps(descs=None, iso=None):
    """{"uefi": [processor types with UEFI firmware], "uefi_secure": [those with secure-boot firmware], "virtio_win": a
    driver ISO is here}: reported with the other caps. The master sends a secure-boot device only where `uefi_secure`
    names its processor type (review of the C fixes, item 7: rewrite() refused it after a quick move's stop)."""
    descs = descriptors() if descs is None else descs
    arches = {d["arch"] for d in descs if d["vars"]}
    for arch in KNOWN:
        if arch not in arches and pick(arch, descs=[]):
            arches.add(arch)
    secure = {d["arch"] for d in descs if d["vars"] and "secure-boot" in d["features"]}
    return {"uefi": sorted(a for a in arches if a), "uefi_secure": sorted(a for a in secure if a),
            "virtio_win": bool(iso if iso is not None else driver_iso())}


# ------------------------------------------------------------------ the device's options
def _machine_of(tokens):
    for i, t in enumerate(tokens[:-1]):
        if t in ("-machine", "-M"):
            first = tokens[i + 1].split(",")
            for j, part in enumerate(first):
                if part.startswith("type="):
                    return part[5:]
                if j == 0 and "=" not in part:
                    return part
    return None


QCOW2_MAGIC = b"QFI\xfb"


def is_qcow2(path):
    try:
        with open(path, "rb") as f:
            return f.read(4) == QCOW2_MAGIC
    except OSError:
        return False


def vars_size(path):
    """The size the firmware sees of a variable store: a qcow2 one's virtual size (its header), else the file's; in
    whole 512-byte sectors, as qcow2 keeps it (a raw template and its qcow2 copy compare equal)."""
    with open(path, "rb") as f:
        head = f.read(32)
    n = int.from_bytes(head[24:32], "big") if head[:4] == QCOW2_MAGIC else os.path.getsize(path)
    return -(-n // 512) * 512


def _to_qcow2(src, dst, fmt):
    import subprocess, twinaxqemu
    subprocess.run([twinaxqemu.bin("qemu-img"), "convert", "-f", fmt, "-O", "qcow2", src, dst], check=True,
                   capture_output=True, timeout=60)


def _vars_copy(fw, workdir, copy=shutil.copyfile, convert=_to_qcow2):
    """The device's own variable store, made from the template once (kept across restarts) -> (path, format). Kept as
    qcow2, the rule libvirt follows: a writable raw flash drive made QEMU refuse `savevm` ("Device 'pflash1' is writable
    but does not support snapshots"), so a running UEFI device could not be snapshotted (second pass 12-08, P-17). A raw
    store from before is converted once, its variables kept; where qemu-img cannot run, the raw store as before."""
    p = os.path.join(workdir, VARS_NAME)
    if not os.path.exists(p):
        tmp = p + ".part"
        copy(fw["vars"], tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    if is_qcow2(p):
        return p, "qcow2"
    try:
        tmp = p + ".qcow2.part"
        convert(p, tmp, "raw")
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
        return p, "qcow2"
    except Exception as err:
        try:
            os.remove(p + ".qcow2.part")
        except OSError:
            pass
        import logging
        logging.getLogger("firmware").warning("its UEFI variable store stays raw (%s): a snapshot of it running is refused", err)
        return p, "raw"


def rewrite(tokens, arch, workdir=None, fw=None, drivers=None, secure=None, copy=shutil.copyfile, convert=_to_qcow2):
    """The options with every firmware name a definition used replaced by this machine's files.
    -> (tokens, extra, notes): `extra` goes at the end of the command (the driver CD, after every disk and card, so their
    addresses never change). Raises Missing when UEFI is asked and this machine has none. A firmware path that exists on
    this machine as written (a user's own file) is left alone. Options asking for neither come back unchanged."""
    toks, out, notes, extra = list(tokens), [], [], []
    ask = wants(toks)
    if secure is None:
        secure = ask["secure"]
    dropped_fw = dropped_drv = False
    # one firmware file of the definition missing here: the whole pair is this machine's (a user's own pair, all there,
    # is left alone as it is)
    swap_pair = any(FW_NAME.search(f or "") and not (os.path.isabs(f) and os.path.exists(f))
                    for f in (_drive_file(v) if t == "-drive" else v for t, v in zip(toks, toks[1:])
                              if t in ("-drive", "-bios", "-pflash")))
    i = 0
    while i < len(toks):
        t, v = toks[i], toks[i + 1] if i + 1 < len(toks) else None
        if t in ("-drive", "-bios", "-pflash", "-fda", "-fdb") and v is not None:
            f = _drive_file(v) if t == "-drive" else v
            # a firmware flash drive goes whether its file is here or not: the pair is replaced together, one drive per
            # unit. A code file that existed was kept beside the replacement pair, and QEMU refused unit 0 twice
            # (Codex part 3, D16)
            if f and FW_NAME.search(f) and swap_pair and (t in ("-bios", "-pflash") or "pflash" in str(v)):
                dropped_fw, i = True, i + 2
                continue
            if f and not (os.path.isabs(f) and os.path.exists(f)):
                if FW_NAME.search(f):
                    dropped_fw, i = True, i + 2
                    continue
                if DRV_NAME.search(f):
                    dropped_drv, i = True, i + 2
                    continue
        out.append(t)
        i += 1
    if dropped_fw:
        if fw is None:
            fw = pick(arch, _machine_of(out), secure)
        if fw is None:
            raise Missing(("this machine has no UEFI firmware with secure boot" if secure else "this machine has no UEFI "
                           "firmware") + f" for {arch} devices: start the device on a machine with twinax's own QEMU "
                           "(it brings the firmware) or with its system's OVMF/edk2 firmware package")
        vars_path, vars_fmt = _vars_copy(fw, workdir, copy, convert) if workdir else (fw["vars"], fw["vars_format"])
        out += ["-drive", f"if=pflash,format={fw['code_format']},unit=0,readonly=on,file={fw['code']}",
                "-drive", f"if=pflash,format={vars_fmt},unit=1,file={vars_path}" + ("" if workdir else ",snapshot=on")]
        if fw.get("smm"):                                   # secure boot: the variable store is only written from SMM
            out += ["-global", "driver=cfi.pflash01,property=secure,value=on"]
            for j, t in enumerate(out[:-1]):
                if t in ("-machine", "-M") and "smm=" not in out[j + 1]:
                    out[j + 1] += ",smm=on"
        notes.append(f"UEFI firmware {os.path.basename(fw['code'])}" + ("" if workdir else " (variables not kept)"))
    if dropped_drv:
        if drivers and arch in ("x86_64", "i386"):
            extra += ["-drive", f"file={drivers},if=none,id=twinaxdrv,media=cdrom,readonly=on,format=raw",
                      "-device", "ide-cd,drive=twinaxdrv"]
            notes.append("Windows driver disk attached as a CD")
        else:
            notes.append("the Windows driver disk is not on this machine yet: the device starts without it")
    return out, extra, notes

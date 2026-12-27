"""CPU feature mask for `-cpu host` devices, so a live move works between same-maker CPUs that differ in a few flags.

A device keeps `-cpu host` minus ONLY the flags another same-maker machine of the cluster lacks (e.g. Intel i7-1360P has `pcid smx`,
the i3-1215U does not). Computed from the machines' reported flags; applied only while such a machine exists; the device keeps the
mask it was started with until it restarts (the running report says which). Flags are compared as QEMU feature names, and only
those QEMU exposes to a guest (hwp, vmx bookkeeping, perf counters ... never reach the guest, so they never block a move).

    qemu_flags(proc_flags)                    -> {QEMU feature names the guest can see}
    mask_for(vendor, flags, others)           -> sorted QEMU names `flags` has and some same-vendor machine of `others` lacks
    effective(flags, mask)                    -> the guest-visible set of a device started with `mask`
    ok_for(src_flags, mask, dst_flags)        -> True when a device started with `mask` on src can run on dst
    apply(tokens, mask)                       -> options with `-cpu host` turned into `-cpu host,-f1,-f2`   (also in agent/launcher.py)"""

# /proc/cpuinfo name -> QEMU name, for the CPUID features a guest can see (the others are dropped)
_SAME = ("fpu vme de pse tsc msr pae mce cx8 apic sep mtrr pge mca cmov pat pse36 clflush mmx fxsr sse sse2 ht syscall nx lm cx16 "
         "ssse3 fma pcid popcnt aes xsave avx f16c rdrand movbe abm bmi1 avx2 smep bmi2 erms invpcid rdseed adx smap clflushopt clwb "
         "umip pku ospke vaes vpclmulqdq gfni serialize waitpkg movdiri movdir64b md_clear arch_capabilities xsavec xsaves xsaveopt "
         "rdtscp 3dnowprefetch smx vmx x2apic ibpb ibrs stibp ssbd fsrm rdpid pclmulqdq tsc_deadline_timer avx_vnni la57 sha_ni "
         "avx512f avx512dq avx512cd avx512bw avx512vl avx512vbmi avx512_vbmi2 avx512_vnni avx512_bitalg avx512_vpopcntdq avx512ifma "
         "avx512_bf16 avx512_fp16 amx_tile amx_int8 amx_bf16 tsc_adjust lahf_lm fsgsbase pdpe1gb ept vpid rtm hle "
         "avx_ifma avx_vnni_int8 avx_vnni_int16 avx_ne_convert cmpccxadd sha512 sm3 sm4 amx_fp16 amx_complex cldemote enqcmd "
         "sse4a misalignsse xop fma4 tbm 3dnow 3dnowext mmxext clzero wbnoinvd")
_RENAME = {"pni": "sse3", "sse4_1": "sse4.1", "sse4_2": "sse4.2", "lahf_lm": "lahf-lm"}
QEMU = {f: _RENAME.get(f, f.replace("_", "-")) for f in _SAME.split()}
QEMU.update({f: n for f, n in _RENAME.items()})
# vmx/ept/vpid describe nested virtualisation: they differ per host setup and are not part of a mask a guest relies on.
# ht is set by QEMU from -smp (measured: `-cpu host,-ht -smp 2` guest still sees HTT=1): same -smp on both ends, never a mask
IGNORED = {"vmx", "ept", "vpid", "tsc-adjust", "lm", "syscall", "nx", "fsgsbase", "pdpe1gb", "ht"}


# One general rule (user, 2026-11-22): a same-maker machine is masked for only when the difference is tiny (at most MAX_MASK flags
# and none of MAJOR). Otherwise it is left out: it gets no live moves with this machine and costs this machine's devices nothing.
MAX_MASK = 3
# A same-maker machine lacking one of these is not worth masking for (option a): hiding AVX/AVX2/FMA/AVX-512 from
# every device would slow all of them for one small node. Such a machine is left out of the mask; moves to and from it are warm or
# quick (ok_for sees the missing feature). Smaller differences (sha-ni, vaes, gfni, ...) are still masked so the pool stays live.
MAJOR = {"avx", "avx2", "fma", "f16c", "avx512f", "avx512dq", "avx512cd", "avx512bw", "avx512vl", "avx512vbmi", "avx512-vbmi2",
         "avx512-vnni", "avx512-bitalg", "avx512-vpopcntdq", "avx512ifma", "avx512-bf16", "avx512-fp16",
         # and what an older QEMU has no name for: `-cpu host,-sha512` would not start there, so these are never masked and a
         # machine without them gets no live move (Duet B-114: they were ignored, and the guest died on them after one)
         "avx-ifma", "avx-vnni-int8", "avx-vnni-int16", "avx-ne-convert", "cmpccxadd", "sha512", "sm3", "sm4", "amx-fp16",
         "amx-complex", "cldemote", "enqcmd", "sse4a", "misalignsse", "xop", "fma4", "tbm", "3dnow", "3dnowext", "mmxext",
         "clzero", "wbnoinvd"}


def qemu_flags(proc_flags):
    return {QEMU[f] for f in (proc_flags or []) if f in QEMU} - IGNORED


def mask_for(vendor, flags, others):
    """Flags (QEMU names) of this machine that some other machine of the same vendor lacks, leaving out any machine that lacks a
    MAJOR feature this one has (it gets warm/quick moves instead). `others` = [{"cpu_vendor", "cpu_flags"}]."""
    mine, gone = qemu_flags(flags), set()
    for o in others:
        if o.get("cpu_vendor") == vendor and o.get("cpu_flags"):
            lack = mine - qemu_flags(o["cpu_flags"])
            if not lack & MAJOR and len(lack) <= MAX_MASK:
                gone |= lack
    return sorted(gone)


def effective(flags, mask):
    return qemu_flags(flags) - set(mask or [])


def ok_for(src_flags, mask, dst_flags):
    return effective(src_flags, mask) <= qemu_flags(dst_flags)


def apply(tokens, mask):
    """`-cpu host[,x]` -> `-cpu host[,x],-f1,-f2` (only a `host` CPU; a named model is already machine independent)."""
    out = list(tokens)
    for i, t in enumerate(out[:-1]):
        if t == "-cpu" and (out[i + 1] == "host" or out[i + 1].startswith("host,")):
            have = set(out[i + 1].split(","))
            out[i + 1] += "".join(f",-{f}" for f in (mask or []) if f"-{f}" not in have)
    return out

"""Engine step 6: the eBPF cable program's logic, compiled for this machine with stand-ins for the kernel's helpers (the
same source file the BPF objects are built from), so it is tested where loading a BPF program needs root. Both builds:
the plain cable (count nothing, redirect) and the counting one (count, drop on the flag, count the drop, redirect)."""
import os, shutil, subprocess, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(HERE, "..", "..", "bpf", "twinax_cable.bpf.c"))
CC = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")

HARNESS = r"""
#define TWINAX_HOST_TEST
#include <stdio.h>
#include <string.h>
#include <linux/bpf.h>
static long bpf_redirect(__u32 ifindex, __u64 flags);
static void *bpf_map_lookup_elem(void *map, const void *key);
static long bpf_map_update_elem(void *map, const void *key, const void *value, __u64 flags);
#include "SRC"

/* one table per map: key -> value bytes (the per-CPU map has one CPU here) */
struct ent { void *map; __u32 key; unsigned char val[32]; int used; };
static struct ent tab[64];
static __u32 redirected = 0;
static long bpf_redirect(__u32 ifindex, __u64 flags) { redirected = ifindex; return TC_ACT_REDIRECT; }
static void *bpf_map_lookup_elem(void *map, const void *key) {
    for (int i = 0; i < 64; i++) if (tab[i].used && tab[i].map == map && tab[i].key == *(const __u32 *)key) return tab[i].val;
    return 0;
}
static long bpf_map_update_elem(void *map, const void *key, const void *value, __u64 flags) {
    void *have = bpf_map_lookup_elem(map, key);
    if (have) return flags == BPF_NOEXIST ? -17 : (memcpy(have, value, 24), 0);
    for (int i = 0; i < 64; i++) if (!tab[i].used) { tab[i].used = 1; tab[i].map = map; tab[i].key = *(const __u32 *)key; memcpy(tab[i].val, value, 24); return 0; }
    return -7;
}
static int send(__u32 ifindex, __u32 len) { struct __sk_buff skb; memset(&skb, 0, sizeof skb); skb.ifindex = ifindex; skb.len = len; redirected = 0; return twinax_cable(&skb); }

int main(void) {
    __u32 a = 11, b = 12, one = 1;
    bpf_map_update_elem(&twinax_peers, &a, &b, BPF_ANY);
    int r1 = send(11, 100), to1 = redirected;
    int r2 = send(99, 60);                                   /* a tap with no peer: passed on */
#ifdef TWINAX_COUNT
    bpf_map_update_elem(&twinax_flags, &a, &one, BPF_ANY);
    int r3 = send(11, 40), to3 = redirected;                  /* flagged: dropped, never redirected */
    struct twinax_stat *st = bpf_map_lookup_elem(&twinax_stats, &a);
    printf("count %d %d %d %d %d %llu %llu %llu\n", r1, to1, r2, r3, to3, st->bytes, st->packets, st->drops);
#else
    (void)one;
    printf("plain %d %d %d\n", r1, to1, r2);
#endif
    return 0;
}
"""


@unittest.skipUnless(CC, "no C compiler on this machine")
class CableProgram(unittest.TestCase):
    def run_build(self, *defines):
        with tempfile.TemporaryDirectory() as d:
            c, exe = os.path.join(d, "t.c"), os.path.join(d, "t")
            with open(c, "w") as f:
                f.write(HARNESS.replace("SRC", SRC))
            subprocess.run([CC, "-O1", "-w", *defines, "-o", exe, c], check=True, capture_output=True)
            return subprocess.run([exe], check=True, capture_output=True, text=True).stdout.split()

    def test_the_plain_cable_redirects_to_the_peer_and_passes_the_rest(self):
        self.assertEqual(self.run_build(), ["plain", "7", "12", "0"])          # TC_ACT_REDIRECT to 12; TC_ACT_OK

    def test_the_counting_cable_counts_drops_on_the_flag_and_counts_the_drop(self):
        out = self.run_build("-DTWINAX_COUNT")
        self.assertEqual(out, ["count", "7", "12", "0", "2", "0", "140", "2", "1"])     # shot, not redirected; 2 frames, 140 bytes, 1 drop


if __name__ == "__main__":
    unittest.main()

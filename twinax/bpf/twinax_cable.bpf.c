// SPDX-License-Identifier: GPL-2.0-only
/* twinax cable: tc ingress classifier that sends every frame arriving on a tap straight to its peer tap.
 * Plain tc program, no CO-RE and no libbpf headers (helpers declared by hand). Build: see Makefile.
 *
 * Two objects are built from this file (engine step 6, the link object):
 *   twinax_cable.o        the cable as before: one map lookup, then redirect.
 *   twinax_cable_count.o  (-DTWINAX_COUNT) the same, plus per-tap counters in a per-CPU map and a drop flag: count the frame,
 *                       drop it when the tap's flag says so (and count the drop), else redirect.
 * Which one a machine loads is decided by the bench of the per-packet cost (cables.py PROGRAMS), never assumed: the kernel
 * already counts every frame of a tap (its interface statistics) and a stop can be a tc filter that exists only while the
 * link is stopped, so the counting program has to earn its extra lookups. */
#include <linux/bpf.h>
#include <linux/pkt_cls.h>

#define SEC(name) __attribute__((section(name), used))

#ifndef TWINAX_HOST_TEST
static long (*bpf_redirect)(__u32 ifindex, __u64 flags) = (void *)BPF_FUNC_redirect;
static void *(*bpf_map_lookup_elem)(void *map, const void *key) = (void *)BPF_FUNC_map_lookup_elem;
static long (*bpf_map_update_elem)(void *map, const void *key, const void *value, __u64 flags) = (void *)BPF_FUNC_map_update_elem;
#endif

#define __uint(name, val) int (*name)[val]
#define __type(name, val) typeof(val) *name

/* ifindex of a tap -> ifindex of its peer tap; filled by twinax/cables.py. */
struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 4096);
    __type(key, __u32);
    __type(value, __u32);
} twinax_peers SEC(".maps");

#ifdef TWINAX_COUNT
/* Frames that arrived on a tap (the device sent them), per CPU so no two CPUs ever write the same line. */
struct twinax_stat {
    __u64 bytes;
    __u64 packets;
    __u64 drops;
};

struct {
    __uint(type, BPF_MAP_TYPE_PERCPU_HASH);
    __uint(max_entries, 4096);
    __type(key, __u32);
    __type(value, struct twinax_stat);
} twinax_stats SEC(".maps");

/* ifindex -> bit 0 = drop everything (the link verb "stop"). Absent = 0. */
struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 4096);
    __type(key, __u32);
    __type(value, __u32);
} twinax_flags SEC(".maps");

#define TWINAX_DROP 1u
#endif

SEC("tc")
int twinax_cable(struct __sk_buff *skb)
{
    __u32 ifindex = skb->ifindex;
#ifdef TWINAX_COUNT
    struct twinax_stat *st = bpf_map_lookup_elem(&twinax_stats, &ifindex);
    __u32 *flags = bpf_map_lookup_elem(&twinax_flags, &ifindex);

    if (!st) {                       /* the tap's first frame: its line is made here, so no loader writes per-CPU values */
        struct twinax_stat zero = {0, 0, 0};
        bpf_map_update_elem(&twinax_stats, &ifindex, &zero, BPF_NOEXIST);
        st = bpf_map_lookup_elem(&twinax_stats, &ifindex);
    }

    if (st) {
        st->bytes += skb->len;
        st->packets += 1;
    }
    if (flags && (*flags & TWINAX_DROP)) {
        if (st)
            st->drops += 1;
        return TC_ACT_SHOT;
    }
#endif
    __u32 *peer = bpf_map_lookup_elem(&twinax_peers, &ifindex);

    return peer ? bpf_redirect(*peer, 0) : TC_ACT_OK;
}

char LICENSE[] SEC("license") = "GPL";

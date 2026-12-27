"""Engine step 6, the link object: what a link is wanted to be (links.py), how one end applies it (agent/linkend.py), and
the link object the API reads (engineobj, enginestate). Spec section 10; the engine plan 6 (link object) of 2026-11-23."""
import json, os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import engineobj, enginestate, linkend, links

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


def view(nodes, networks):
    return {"id": LAB, "nodes": nodes, "networks": networks}


def node(nid, ifs, typ="qemu"):
    return {"id": nid, "name": f"n{nid}", "type": typ, "interfaces": {i: {"name": f"e{i}", "network_id": n} for i, n in ifs.items()}}


P2P = view({1: node(1, {0: 1}), 2: node(2, {0: 1})}, {1: {"id": 1, "visibility": 0}})


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


STOP_ROWS = json.dumps([{"protocol": "all", "pref": 1, "kind": "matchall", "chain": 0},
                        {"protocol": "all", "pref": 1, "kind": "matchall", "chain": 0, "options": {"handle": 1}}])   # tc -j: a stop's drop


class Runner:
    def __init__(self, answers=None):
        self.cmds, self.answers = [], answers or {}

    def __call__(self, cmd):
        self.cmds.append(list(cmd))
        for prefix, ans in self.answers.items():
            if " ".join(cmd).startswith(prefix):
                return ans
        return 0, ""


class Values(unittest.TestCase):
    def test_the_values_are_kept_when_conditioning_goes_off_and_come_back_when_it_goes_on(self):
        c = linkend.check({"delay_ms": 50, "jitter_ms": 10, "loss_pct": 5})
        self.assertTrue(c["on"])                                               # the first values sent take effect
        off = linkend.check({"on": False}, c)
        self.assertEqual((off["on"], off["delay_ms"], off["jitter_ms"], off["loss_pct"]), (False, 50, 10, 5))
        self.assertEqual(linkend.netem_args(off), [])                          # off the wire...
        on = linkend.check({"on": True}, off)
        self.assertEqual(linkend.netem_args(on), linkend.netem_args(c))        # ...and back without being sent again
        self.assertEqual(linkend.check({"rate_kbit": 1000}, on)["delay_ms"], 50)   # a field not sent keeps its value

    def test_each_wrong_value_is_one_sentence(self):
        for body, words in (({"jitter_ms": 5}, "jitter needs a delay"), ({"reorder_pct": 5}, "reorder needs a delay"),
                            ({"loss_pct": 101}, "between 0 and 100"), ({"delay_ms": "x"}, "must be a number"),
                            ({"delay_ms": True}, "must be a number"), ({"speed": 1}, "not a conditioning value"),
                            ({"on": "yes"}, "on is true or false")):
            with self.assertRaises(linkend.Invalid) as e:
                linkend.check(body)
            self.assertIn(words, str(e.exception))

    def test_netem_arguments_golden(self):
        c = linkend.check({"delay_ms": 50, "jitter_ms": 10, "loss_pct": 5, "rate_kbit": 1000, "duplicate_pct": 10, "reorder_pct": 10, "corrupt_pct": 10})
        self.assertEqual(linkend.netem_args(c), ["limit", "64", "delay", "50ms", "10ms", "loss", "5%", "duplicate", "10%", "reorder", "10%",
                                                 "corrupt", "10%", "rate", "1000kbit"])       # 1 Mbit/s for 250 ms: 21 frames, 64 at least
        self.assertEqual(linkend.netem_args(linkend.check({"loss_pct": 0.5})), ["loss", "0.5%"])
        self.assertEqual(linkend.netem_args(linkend.check({"delay_ms": 1})), ["limit", "1000", "delay", "1ms"])      # never below netem's own
        self.assertEqual(linkend.netem_args(linkend.check({})), [])

    def test_the_queue_never_holds_more_than_its_bytes(self):
        """Review 1, item 12: delay 5000 ms made a queue of 500 000 frames per direction, in kernel memory."""
        big = linkend.netem_args(linkend.check({"delay_ms": 5000}))
        self.assertLessEqual(int(big[1]) * linkend.FRAME, 16 << 20)
        self.assertEqual(linkend.netem_args(linkend.check({"rate_kbit": 10000}))[:2], ["limit", "166"])   # 10 Mbit/s for 200 ms
        old = linkend.QUEUE_BYTES
        try:
            linkend.set_reserve(512)                                       # a machine reserving 512 MB: 8 MB of queue at most
            self.assertEqual(int(linkend.netem_args(linkend.check({"delay_ms": 5000}))[1]), (8 << 20) // linkend.FRAME)
        finally:
            linkend.QUEUE_BYTES = old

    def test_the_fingerprint_follows_every_value_an_end_applies(self):
        base = {"stopped": False, "down": False, "conditioning": linkend.check({"delay_ms": 5})}
        sigs = {linkend.sig(base), linkend.sig({**base, "stopped": True}), linkend.sig({**base, "down": True}),
                linkend.sig({**base, "conditioning": linkend.check({"delay_ms": 6})})}
        self.assertEqual(len(sigs), 4)
        self.assertEqual(linkend.sig(base), linkend.sig(json.loads(json.dumps(base))))
        off = {**base, "conditioning": linkend.check({"on": False}, base["conditioning"])}
        self.assertEqual(linkend.sig(off), linkend.sig({"stopped": False, "down": False, "conditioning": None}))   # off = nothing on the wire


class Apply(unittest.TestCase):
    def test_conditioning_and_stop_are_one_tc_call_each_and_idempotent(self):
        r = Runner()
        want = {"stopped": True, "conditioning": linkend.check({"delay_ms": 20})}
        got = linkend.apply("vunl0_1_0", want, r)
        self.assertEqual(got["errors"], [])
        self.assertEqual(r.cmds, [["tc", "qdisc", "replace", "dev", "vunl0_1_0", "root", "netem", "limit", "2000", "delay", "20ms",
                                   "corrupt", "0%", "rate", "0bit"],
                                  ["tc", "qdisc", "add", "dev", "vunl0_1_0", "clsact"],
                                  ["tc", "filter", "add", "dev", "vunl0_1_0", "ingress", "pref", "1", "handle", "1", "matchall", "action", "drop"],
                                  ["tc", "filter", "add", "dev", "vunl0_1_0", "egress", "pref", "1", "handle", "1", "matchall", "action", "drop"]])
        r.cmds.clear()
        self.assertEqual(linkend.apply("vunl0_1_0", want, r, prev=want), {"conditioning": "same", "stopped": "same", "errors": []})
        self.assertEqual(r.cmds, [])

    def test_a_limit_taken_off_is_taken_off_the_wire(self):
        """Duet A-701: a replace changes the netem in place and the kernel keeps the rate and corruption no word is said
        about; the read-back only asked whether a netem was there. The outputs are tc's own (5.15 and 6.17)."""
        r = Runner()
        linkend.apply("t", {"conditioning": linkend.check({"delay_ms": 50})}, r, prev={"conditioning": linkend.check({"delay_ms": 50, "rate_kbit": 1000, "corrupt_pct": 5})})
        self.assertEqual(r.cmds[0][-4:], ["corrupt", "0%", "rate", "0bit"])
        r.cmds.clear()
        linkend.apply("t", {"conditioning": linkend.check({"rate_kbit": 1000})}, r)
        self.assertEqual((r.cmds[0][-4:], r.cmds[0].count("rate")), (["rate", "1000kbit", "corrupt", "0%"], 1))
        left = '[{"kind":"netem","options":{"limit":1000,"delay":{"delay":0.05,"jitter":0,"correlation":0},"rate":{"rate":125000}}}]'
        says = lambda out: lambda cmd, **k: (0, out if "qdisc" in cmd else "[]")
        self.assertFalse(linkend.verify("t", {"conditioning": linkend.check({"delay_ms": 50})}, says(left)))
        self.assertTrue(linkend.verify("t", {"conditioning": linkend.check({"delay_ms": 50, "rate_kbit": 1000})}, says(left)))
        self.assertTrue(linkend.verify("t", {"conditioning": linkend.check({"delay_ms": 50})}, says(left.replace(',"rate":{"rate":125000}', ""))))

    def test_applied_again_after_a_restart_is_not_an_error(self):
        r = Runner({"tc filter add": (2, "RTNETLINK answers: File exists"), "tc qdisc add": (2, "Error: Exclusivity flag on")})
        self.assertEqual(linkend.apply("t", {"stopped": True}, r)["errors"], [])
        r = Runner({"tc filter add": (2, "Error: Filter already exists.")})        # the newer tc's wording (server-1, 2026-11-29)
        self.assertEqual(linkend.apply("t", {"stopped": True}, r)["errors"], [])
        r = Runner({"tc filter del": (2, "Error: Cannot find specified filter chain."), "tc qdisc del": (2, "Error: Invalid qdisc name: must match existing qdisc.")})
        self.assertEqual(linkend.apply("t", {"stopped": False}, r)["errors"], [])
        r = Runner({"tc filter del": (2, "Error: Parent Qdisc doesn't exists.")})              # a start after a start: no hook at all
        self.assertEqual(linkend.apply("t", {"stopped": False}, r)["errors"], [])
        r = Runner({"tc qdisc replace": (2, "Error: Cannot find device \"t\"")})
        self.assertEqual(len(linkend.apply("t", {"conditioning": linkend.check({"delay_ms": 1})}, r)["errors"]), 1)

    def test_off_removes_only_a_netem_and_start_removes_the_drop(self):
        r = Runner({"tc -j filter show": (0, STOP_ROWS)})
        linkend.apply("t", {"stopped": False, "conditioning": linkend.check({"on": False}, linkend.check({"delay_ms": 3}))}, r)
        self.assertEqual(r.cmds, [["tc", "qdisc", "del", "dev", "t", "root", "netem"],          # the device's own queue is not ours
                                  ["tc", "-j", "filter", "show", "dev", "t", "ingress"], ["tc", "-j", "filter", "show", "dev", "t", "egress"],
                                  ["tc", "qdisc", "del", "dev", "t", "clsact"]])              # no hook left on every frame

    def test_a_start_lists_both_hooks_while_still_stopped_and_never_grafts_a_flowing_link(self):
        """fixes10b review of part 6, item 2: a start deleted the drops (traffic flowing), then an empty clsact (a qdisc
        graft: every frame sent to the device while the kernel parks its queues is lost). Now both hooks are listed while
        the stop still holds: only the stop's filters there -> one clsact delete (the drop ends inside the graft);
        anything else (a cable's tc filter) -> the two drops, the clsact stays; nothing -> nothing."""
        on = {"stopped": True}
        for answers, want in (
                ({"tc -j filter show": (0, STOP_ROWS)}, [["tc", "qdisc", "del", "dev", "t", "clsact"]]),
                ({"tc -j filter show dev t ingress": (0, json.dumps(json.loads(STOP_ROWS) + [{"pref": 49152, "kind": "bpf"}])),
                  "tc -j filter show dev t egress": (0, STOP_ROWS)},
                 [["tc", "filter", "del", "dev", "t", "ingress", "pref", "1"], ["tc", "filter", "del", "dev", "t", "egress", "pref", "1"]]),
                ({"tc -j filter show": (0, "[]")}, []),
                ({"tc -j filter show dev t egress": (2, "Error: busy")},
                 [["tc", "filter", "del", "dev", "t", "ingress", "pref", "1"], ["tc", "filter", "del", "dev", "t", "egress", "pref", "1"]])):
            r = Runner(answers)
            got = linkend.apply("t", {"stopped": False}, r, prev=on)
            shows = [["tc", "-j", "filter", "show", "dev", "t", h] for h in ("ingress", "egress")]
            self.assertEqual(r.cmds, shows + want, answers)
            self.assertEqual(got["errors"], [])
        r = Runner({"tc -j filter show": (0, STOP_ROWS), "tc qdisc del": (2, "Error: the kernel said no")})
        self.assertEqual(len(linkend.apply("t", {"stopped": False}, r, prev=on)["errors"]), 1)    # a start that failed is said

    def test_a_start_deletes_the_drop_only_where_it_is(self):
        """12-13 regression: a fresh start (nothing known) on a port whose only filter is the cable's deleted the stop's drop
        on both hooks; the newer tc says "Filter with specified priority/protocol not found", taken as a failure, and the
        link's values were retried with backoff for up to a minute (a suspend right after it was never applied)."""
        nf = (2, "Error: Filter with specified priority/protocol not found.")
        r = Runner({"tc -j filter show dev t ingress": (0, '[{"pref":49152,"kind":"bpf"}]'), "tc -j filter show dev t egress": (0, "[]"),
                    "tc filter del": nf})
        got = linkend.apply("t", {"stopped": False}, r)
        self.assertEqual([c for c in r.cmds if c[:3] == ["tc", "filter", "del"]], [])
        self.assertEqual(got["errors"], [])
        r = Runner({"tc -j filter show dev t ingress": (0, json.dumps(json.loads(STOP_ROWS) + [{"pref": 49152, "kind": "bpf"}])),
                    "tc -j filter show dev t egress": (0, '[{"pref":49152,"kind":"bpf"}]'), "tc filter del": (0, "")})
        linkend.apply("t", {"stopped": False}, r)
        self.assertEqual([c for c in r.cmds if c[:3] == ["tc", "filter", "del"]], [["tc", "filter", "del", "dev", "t", "ingress", "pref", "1"]])
        r = Runner({"tc -j filter show dev t egress": (2, "Error: busy"), "tc filter del": nf})      # a hook not read: both, "not found" is fine
        self.assertEqual(linkend.apply("t", {"stopped": False}, r)["errors"], [])

    def test_a_start_keeps_the_hook_a_cable_filter_sits_on(self):
        r = Runner({"tc -j filter show dev t ingress": (0, '[{"pref":49152,"kind":"bpf"}]')})
        linkend.apply("t", {"stopped": False}, r)
        self.assertNotIn(["tc", "qdisc", "del", "dev", "t", "clsact"], r.cmds)

    def test_a_cable_program_flag_takes_the_stop_and_a_start_clears_both_ways(self):
        r, flags = Runner(), []
        flag = lambda dev, on: flags.append((dev, on)) or True
        linkend.apply("t", {"stopped": True}, r, prev={"stopped": False}, flag=flag)
        self.assertEqual((flags, [c for c in r.cmds if c[1] == "filter"]), ([("t", True)], []))
        r.answers = {"tc -j filter show": (0, STOP_ROWS)}
        linkend.apply("t", {"stopped": False}, r, prev={"stopped": True}, flag=flag)
        self.assertEqual(flags[-1], ("t", False))
        self.assertIn(["tc", "qdisc", "del", "dev", "t", "clsact"], r.cmds)                     # a drop made before the cable goes too
        r2 = Runner()
        linkend.apply("t", {"stopped": True}, r2, prev={"stopped": False}, flag=lambda dev, on: False)   # not a cabled tap: the filter
        self.assertIn(["tc", "filter", "add", "dev", "t", "ingress", "pref", "1", "handle", "1", "matchall", "action", "drop"], r2.cmds)

    def test_how_each_end_shows_a_pulled_cable(self):
        self.assertEqual(linkend.pull_how("qemu", "twinax"), "qmp")
        self.assertIsNone(linkend.pull_how("qemu", "eve", "vunl0_1_0", is_veth=lambda d: False))
        self.assertEqual(linkend.pull_how("docker", "twinax"), "carrier")
        self.assertEqual(linkend.pull_how("docker", "eve", "vunl0_1_0", is_veth=lambda d: True), "carrier")
        self.assertIsNone(linkend.pull_how("vpcs", "twinax"))
        self.assertIsNone(linkend.pull_how("iol", "twinax"))
        self.assertIn("stop the link instead", linkend.why_not_pulled("vpcs", "twinax"))

    def test_veth_or_tap_is_read_from_the_kernel(self):
        with tempfile.TemporaryDirectory() as d:
            for dev, idx, peer, tun in (("tap0", 5, 5, True), ("veth0", 6, 7, False)):
                os.makedirs(f"{d}/{dev}")
                write(f"{d}/{dev}/ifindex", str(idx))
                write(f"{d}/{dev}/iflink", str(peer))
                if tun:
                    write(f"{d}/{dev}/tun_flags", "0x1002")
            self.assertEqual((linkend.is_veth("tap0", d), linkend.is_veth("veth0", d), linkend.is_veth("gone", d)), (False, True, False))


class Counters(unittest.TestCase):
    NET_DEV = ("Inter-|   Receive                                                |  Transmit\n"
               " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed\n"
               "    lo:  100       2    0    0    0     0          0         0      100       2    0    0    0     0       0          0\n"
               "nt9858adcd0200: 5000 50 0 3 0 0 0 0 7000 70 0 4 0 0 0 0\n")

    def test_one_read_of_proc_net_dev_gives_every_port_from_the_devices_side(self):
        got = linkend.proc_net_dev(self.NET_DEV, {"nt9858adcd0200"})
        self.assertEqual(got, {"nt9858adcd0200": {"tx": {"bytes": 5000, "packets": 50, "drops": 3}, "rx": {"bytes": 7000, "packets": 70, "drops": 4}}})
        self.assertIn("lo", linkend.proc_net_dev(self.NET_DEV))

    def test_sysfs_statistics_and_a_missing_interface(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(f"{d}/t/statistics")
            for f, v in zip(linkend.STAT_FILES, (1, 2, 3, 4, 5, 6)):
                write(f"{d}/t/statistics/{f}", str(v))
            self.assertEqual(linkend.counters("t", d), {"tx": {"bytes": 1, "packets": 2, "drops": 3}, "rx": {"bytes": 4, "packets": 5, "drops": 6}})
            self.assertIsNone(linkend.counters("gone", d))

    def test_drops_of_a_stop_and_of_netem_from_tc(self):
        flt = json.dumps([{"pref": 1, "kind": "matchall"}, {"pref": 1, "kind": "matchall", "options": {"actions": [{"kind": "gact", "stats": {"packets": 7}}]}}])
        r = Runner({"tc -s -j filter show dev t ingress": (0, flt), "tc -s -j qdisc show": (0, json.dumps([{"kind": "netem", "drops": 9}]))})
        self.assertEqual(linkend.tc_drops("t", r), {"stop_tx": 7, "stop_rx": 0, "conditioning": 9})


class Store(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.s = links.Store(self.d.name)
        self.table = engineobj.link_table(P2P)

    def test_set_answers_new_and_previous_and_survives_a_new_store(self):
        l = self.table["l1-0"]
        new, prev = self.s.set(LAB, "l1-0", l, lambda r: {**r, "stopped": True})
        self.assertIsNone(prev)
        self.assertTrue(new["stopped"])
        again, prev = links.Store(self.d.name).set(LAB, "l1-0", l, lambda r: {**r, "stopped": False})
        self.assertTrue(prev["stopped"])                                          # read back from the disk
        self.assertFalse(again["stopped"])
        self.assertEqual(os.listdir(self.d.name), [f"{LAB}.json"])                 # no half-written file left beside it

    def test_another_cable_on_the_same_port_does_not_inherit_the_values(self):
        self.s.set(LAB, "l1-0", self.table["l1-0"], lambda r: {**r, "stopped": True})
        recabled = engineobj.link_table(view({1: node(1, {0: 1}), 3: node(3, {0: 1})}, {1: {"id": 1, "visibility": 0}}))
        self.assertEqual(self.s.all(LAB, recabled), {})
        self.assertIsNone(self.s.get(LAB, "l1-0", recabled["l1-0"]))
        self.assertEqual(list(self.s.prune(LAB, recabled)), ["l1-0"])
        self.assertFalse(self.s.has(LAB))                                         # the last record gone: no file

    def test_a_removed_cable_forgets_its_values(self):
        self.s.set(LAB, "l1-0", self.table["l1-0"], lambda r: {**r, "stopped": True})
        self.assertEqual(list(self.s.prune(LAB, {})), ["l1-0"])
        self.assertEqual(self.s.all(LAB), {})


class Ends(unittest.TestCase):
    def test_a_cable_gives_both_ends_the_stop_and_the_conditioning_and_each_its_own_pull(self):
        rec = {**links.blank(), "stopped": True, "disconnected": {"a": True, "b": False}, "conditioning": linkend.check({"delay_ms": 5})}
        self.assertEqual(links.for_end(rec, "a")["down"], True)
        self.assertEqual(links.for_end(rec, "b")["down"], False)
        self.assertTrue(links.for_end(rec, "b")["stopped"])
        self.assertIsNone(links.for_end(None, "a"))                              # no record: the wire is left as it is

    def test_a_loop_cable_applies_once_per_port(self):
        loop = view({1: node(1, {0: 1, 1: 1})}, {1: {"id": 1, "visibility": 0}})
        table = engineobj.link_table(loop)
        self.assertEqual(list(table), ["l1-0"])
        with tempfile.TemporaryDirectory() as d:
            s = links.Store(d)
            s.set(LAB, "l1-0", table["l1-0"], lambda r: {**r, "disconnected": {"a": False, "b": True}})
            wants = links.by_port(s, LAB, table)
        self.assertEqual(sorted(wants), [(1, 0), (1, 1)])
        self.assertEqual((wants[(1, 0)]["down"], wants[(1, 1)]["down"]), (False, True))

    def test_a_network_of_five_is_five_links_and_stopping_one_touches_no_other(self):
        lan = view({n: node(n, {0: 7}) for n in range(1, 6)}, {7: {"id": 7, "visibility": 1}})
        table = engineobj.link_table(lan)
        self.assertEqual(sorted(table), [f"l{n}-0" for n in range(1, 6)])
        with tempfile.TemporaryDirectory() as d:
            s = links.Store(d)
            s.set(LAB, "l3-0", table["l3-0"], lambda r: {**r, "stopped": True})
            self.assertEqual(list(links.by_port(s, LAB, table)), [(3, 0)])

    def test_the_launch_spec_ports_carry_what_each_must_apply(self):
        ports = [{"iface": 0, "net_vni": 5}, {"iface": 1, "net_vni": None}]
        out = links.annotate(ports, 2, {(2, 0): {"stopped": True}})
        self.assertEqual(out, [{"iface": 0, "net_vni": 5, "link": {"stopped": True}}, {"iface": 1, "net_vni": None}])
        self.assertEqual(links.annotate(ports, 2, {}), ports)

    def test_a_link_is_pending_until_the_member_reports_what_was_asked(self):
        table = engineobj.link_table(P2P)
        rec = {**links.blank(), "stopped": True, "ends": links.ends_key(table["l1-0"])}
        where = lambda n: "remote" if n == 2 else "here"
        self.assertEqual(links.pending(table, {"l1-0": rec}, {}, where), ["l1-0"])
        done = {2: {"0": linkend.sig(links.for_end(rec, "b"))}}
        self.assertEqual(links.pending(table, {"l1-0": rec}, done, where), [])
        self.assertEqual(links.pending(table, {"l1-0": rec}, {}, lambda n: None), [])     # nothing runs: applied at its start


class Objects(unittest.TestCase):
    def test_a_direction_never_set_shows_what_is_on_its_wire(self):
        table = engineobj.link_table(P2P)
        rec = {**links.blank(), "conditioning": {"a": linkend.check({"delay_ms": 3}), "b": None}, "ends": links.ends_key(table["l1-0"])}
        f = {"view": P2P, "links": {"l1-0": rec}, "quality": {(2, 0): {"delay_ms": 40, "jitter_ms": 0, "loss_pct": 0, "rate_kbit": 0}}}
        [o] = engineobj.link_objects(f)
        self.assertEqual((o["conditioning"]["a"]["delay_ms"], o["conditioning"]["b"]["delay_ms"], o["conditioning"]["b"]["on"]), (3, 40, True))
        self.assertIsNone(links.for_end(rec, "b")["conditioning"])               # and the wire there is not touched
        r = Runner()
        self.assertEqual(linkend.apply("t", links.for_end(rec, "b"), r)["conditioning"], "untouched")
        self.assertFalse(any(c[1] == "qdisc" and "netem" in c for c in r.cmds))

    def test_link_state_reads_the_per_end_disconnect(self):
        self.assertEqual(enginestate.link_state({"disconnected": {"a": False, "b": False}}), "up")
        self.assertEqual(enginestate.link_state({"disconnected": {"a": False, "b": True}}), "disconnected")
        self.assertEqual(enginestate.link_state({"stopped": True, "disconnected": {"a": False, "b": False}}), "stopped")

    def test_the_link_object_carries_its_values_counters_and_pending(self):
        table = engineobj.link_table(P2P)
        rec = {**links.blank(), "stopped": True, "conditioning": linkend.check({"on": False}, linkend.check({"delay_ms": 9})),
               "ends": links.ends_key(table["l1-0"])}
        cnt = {"tx": {"bytes": 1, "packets": 1, "drops": 0}, "rx": {"bytes": 2, "packets": 2, "drops": 0}}
        f = {"view": P2P, "usage": {"1": {}}, "remote": {"2": {"state": "running"}}, "links": {"l1-0": rec}, "counters": {(1, 0): cnt},
             "counters_since": {(1, 0): 1000}, "link_sigs": {}}
        [o] = engineobj.link_objects(f)
        self.assertEqual((o["state"], o["stopped"], o["disconnected"], o["live"], o["pending"]), ("stopped", True, {"a": False, "b": False}, True, True))
        self.assertEqual((o["conditioning"]["a"]["on"], o["conditioning"]["a"]["delay_ms"]), (False, 9))      # a one-set record: both
        self.assertEqual(o["conditioning"]["b"]["delay_ms"], 9)
        self.assertEqual(o["counters"], {"a": {**cnt, "since": 1000}, "b": None})
        for k in engineobj.SHAPES["link"]["always"]:
            self.assertIn(k, o)
        f["link_sigs"] = {2: {"0": linkend.sig(links.for_end(rec, "b"))}}
        self.assertFalse(engineobj.link_objects(f)[0]["pending"])
        lab = engineobj.lab_object({**f, "link_sigs": {}})
        self.assertFalse(lab["settled"])                                          # a pending link holds "settled" back (spec section 7)


if __name__ == "__main__":
    unittest.main()


class LabIdChecked(unittest.TestCase):
    def test_a_lab_id_never_names_a_file_outside_the_store(self):
        """Audit L15-17: the link store built file paths from the lab id unchecked."""
        import tempfile
        st = links.Store(tempfile.mkdtemp())
        for bad in ("../x", "a/b", "", ".hidden"):
            with self.assertRaises(ValueError):
                st._file(bad)
        self.assertTrue(st._file("9858adcd-4628-4df5-a179-9106e3c27500").endswith(".json"))

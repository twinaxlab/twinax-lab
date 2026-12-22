"""/status as one platform: pooled totals from counted members, per-machine tiles, devices tagged with their machine."""
import os, sys, unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import statuspool
import clusterstate as cs


def base():
    return {"twinax": "x", "cpus": 4, "cpu_pct": 50.0, "mem_total_mb": 8000, "mem_used_mb": 4000, "disk_total_gb": 100, "disk_used_gb": 40,
            "swap_total_mb": 2000, "swap_used_mb": 100, "counts": {"qemu": 1, "iol": 0, "dynamips": 0, "docker": 0, "vpcs": 0}, "load": [1, 1, 1],
            "running": [{"tenant": 1, "node": 1, "lab": "a.unl", "name": "r1", "type": "qemu", "cpu_pct": 5}]}


def member(mid, state="healthy", cpu=20.0, cpus=12):
    return cs.Member(id=mid, name=mid, addr="x", state=state,
                     caps={"ram_mb": 16000, "cpus": cpus, "disk_gb": 200, "swap_mb": 4000},
                     res={"ram_free_mb": 12000, "disk_free_gb": 150, "cpu_pct": cpu, "swap_used_mb": 10})


describe = lambda lab, node: {"name": f"n{node}", "type": "iol", "template": "iol", "ram_mb": 256}


class Pooled(unittest.TestCase):
    def test_a_devices_row_carries_its_user(self):
        """fixes2 review, item 9: a device a member runs was listed with tenant None (the admin's stop of it sent null)."""
        reports = {"m1": {"running": [{"lab": "L", "node": 5, "state": "running"}]}}
        d = lambda lab, node: {**describe(lab, node), "tenant": 3}
        rows = statuspool.pooled(base(), [member("m1")], reports, "hp", d)["running"]
        self.assertEqual([(r["node"], r["tenant"]) for r in rows], [(1, 1), (5, 3)])

    def test_the_platform_survives_pooling(self):
        """EVE removal, Part 1: /status says "eve" or "standalone"; the pooled answer of a cluster keeps it."""
        b = {**base(), "platform": "standalone"}
        self.assertEqual(statuspool.pooled(b, [member("s1")], {}, "hp", describe)["platform"], "standalone")

    def test_no_cluster_is_unchanged(self):
        b = base()
        self.assertIs(statuspool.pooled(b, [], {}, "hp", describe), b)
        self.assertNotIn("cluster", b)

    def test_totals_are_the_sum_and_cpu_is_weighted_by_cores(self):
        s = statuspool.pooled(base(), [member("s1")], {}, "hp", describe)
        self.assertEqual((s["cpus"], s["mem_total_mb"], s["mem_used_mb"], s["disk_total_gb"], s["disk_used_gb"]), (16, 24000, 8000, 300, 90))
        self.assertEqual((s["swap_total_mb"], s["swap_used_mb"]), (6000, 110))      # swap summed apart from RAM
        self.assertEqual(s["cpu_pct"], round((4 * 50 + 12 * 20) / 16, 1))
        self.assertEqual(s["load"], [1, 1, 1])                                       # old keys stay

    def test_uncounted_member_is_shown_not_summed(self):
        s = statuspool.pooled(base(), [member("s1"), member("s2", state="offline")], {}, "hp", describe)
        self.assertEqual(s["cpus"], 16)
        self.assertEqual((s["cluster"]["counted"], s["cluster"]["excluded"]), (2, 1))
        off = [m for m in s["cluster"]["machines"] if m["id"] == "s2"][0]
        self.assertEqual((off["state"], off["counted"]), ("offline", False))

    def test_a_machine_set_to_no_new_devices_still_shows_the_devices_it_runs(self):
        """Look work 12-19: drained, it keeps running what it has; its devices left Running devices and its numbers went blank.
        It stays out of the totals: those say what new devices can use."""
        rep = {"s1": {"running": [{"lab": "L", "node": 2, "state": "running"}]}}
        s = statuspool.pooled(base(), [member("s1", state="draining")], rep, "hp", describe)
        self.assertEqual([(r["machine"], r["node"]) for r in s["running"]], [("hp", 1), ("s1", 2)])
        t = [m for m in s["cluster"]["machines"] if m["id"] == "s1"][0]
        self.assertEqual((t["counted"], t["answers"], t["devices"], t["cpu_pct"]), (False, True, 1, 20.0))
        self.assertEqual((s["cpus"], s["cluster"]["counted"]), (4, 1))
        self.assertFalse([m for m in statuspool.pooled(base(), [member("s1", state="offline")], rep, "hp", describe)["cluster"]["machines"] if m["id"] == "s1"][0]["answers"])

    def test_devices_from_all_members_tagged_with_machine(self):
        rep = {"s1": {"running": [{"lab": "L", "node": 2, "state": "running"}, {"lab": "L", "node": 3, "state": "stopped"}]},
               "s2": {"running": [{"lab": "L", "node": 4, "state": "running"}]}}
        s = statuspool.pooled(base(), [member("s1"), member("s2", state="unreachable")], rep, "hp", describe)
        self.assertEqual([(r["machine"], r["node"]) for r in s["running"]], [("hp", 1), ("s1", 2)])   # stopped and uncounted-machine rows dropped
        self.assertEqual(s["counts"]["iol"], 1)
        self.assertEqual({m["id"]: m["devices"] for m in s["cluster"]["machines"]}, {"master": 1, "s1": 1, "s2": 0})

    def test_agent_beside_the_master_is_the_master_counted_once(self):
        here = member("loc")
        here.caps["agent_port"] = 8492
        rep = {"loc": {"running": [{"lab": "L", "node": 5, "state": "running"}]}}
        s = statuspool.pooled(base(), [member("s1"), here], rep, "hp", describe)
        self.assertEqual((s["cpus"], s["mem_total_mb"]), (16, 24000))                 # the master's host is not added twice
        self.assertEqual([m["id"] for m in s["cluster"]["machines"]], ["master", "s1"])
        self.assertEqual([r["machine"] for r in s["running"] if r["node"] == 5], ["hp"])
        self.assertEqual({m["id"]: m["devices"] for m in s["cluster"]["machines"]}, {"master": 2, "s1": 0})

    def test_member_without_cpu_pct_is_left_out_of_the_average(self):
        s = statuspool.pooled(base(), [member("s1", cpu=None)], {}, "hp", describe)
        self.assertEqual(s["cpu_pct"], 50.0)

    def test_member_devices_carry_cpu_ram_uptime_and_the_lab_id(self):
        rep = {"s1": {"running": [{"lab": "L", "node": 2, "state": "running", "cpu_pct": 7.5, "mem_mb": 300, "up_s": 61}]}}
        s = statuspool.pooled(base(), [member("s1")], rep, "hp", describe)
        r = [x for x in s["running"] if x["member"] == "s1"][0]
        self.assertEqual((r["cpu_pct"], r["mem_mb"], r["uptime_s"], r["lab_id"]), (7.5, 300, 61, "L"))

    def test_a_devices_row_has_its_port_memory_share_and_disk(self):
        """Audit 12-13, C1-12: Port, memory % and Disk were empty for every device (the old status filled them)."""
        rep = {"s1": {"running": [{"lab": "L", "node": 2, "state": "running", "mem_mb": 64, "disk_mb": 812}]}}
        d = lambda lab, node: {**describe(lab, node), "tenant": 1, "port": 32770}
        r = [x for x in statuspool.pooled(base(), [member("s1")], rep, "hp", d)["running"] if x["member"] == "s1"][0]
        self.assertEqual((r["port"], r["mem_pct"], r["hdd_mb"]), (32770, 25.0, 812))

    def test_machine_tiles_carry_load_and_memory_merging(self):
        m = member("s1")
        m.res = {**m.res, "load1": 0.42, "ksm_shared_mb": 120}
        m2 = member("s2")
        s = statuspool.pooled({**base(), "ksm": {"enabled": True, "saved_mb": 9}}, [m, m2], {}, "hp", describe)
        t = {x["id"]: x for x in s["cluster"]["machines"]}
        self.assertEqual((t["master"]["load"], t["master"]["ksm"]), (1, {"enabled": True, "saved_mb": 9}))
        self.assertEqual((t["s1"]["load"], t["s1"]["ksm"]), (0.42, {"enabled": True, "saved_mb": 120}))
        self.assertEqual((t["s2"]["load"], t["s2"]["ksm"]["enabled"]), (None, False))      # no KSM figure: "off"


class Platform(unittest.TestCase):
    """EVE removal: host_status says this server stands on its own (Part 8: nothing of EVE is read any more)."""
    def core(self):
        from unittest.mock import patch
        with patch("os.makedirs"):                     # core makes its folders under /opt at import
            import core
        return core

    def status(self):
        from unittest.mock import patch
        core = self.core()
        texts = {"/proc/meminfo": "MemTotal: 8000000 kB\nMemAvailable: 4000000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"}
        disk = type("du", (), {"total": 100 << 30, "used": 40 << 30, "free": 60 << 30})()
        with patch.object(core, "_text", lambda p, **kw: texts.get(p, "0")), \
                patch.object(core.shutil, "disk_usage", lambda p: disk), patch.object(core, "run", lambda *a, **kw: ""), \
                patch.object(core, "lab_paths", lambda *a, **kw: {}), \
                patch.object(core, "wall_here", lambda *a, **kw: None), patch.object(core, "cpu_percent", lambda: 0.0), \
                patch.object(core, "nat_view", lambda: {}):
            return core.host_status()

    def test_host_status_says_standalone_and_nothing_of_eve(self):
        s = self.status()
        self.assertEqual(s["platform"], "standalone")
        self.assertFalse({"eve_installed", "eve_candidate"} & set(s))     # always blank since the cutover: gone (C1-16)
        self.assertFalse(hasattr(self.core(), "EVE_API"))


if __name__ == "__main__":
    unittest.main()

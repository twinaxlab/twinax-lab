import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import clusterstate as cs


def hb(seq, rtt=10, loss=0.0, ts=None, res=None):
    return {"seq": seq, "rtt_ms": rtt, "loss_pct": loss, "ts": ts, "res": res or {}}


class Health(unittest.TestCase):
    def setUp(self):
        self.m = cs.Member(id="m1", name="sat", addr="100.64.90.54", state="healthy", last_seen=0.0)

    def test_degrade_needs_three_bad(self):
        for i in (1, 2):
            self.assertEqual(cs.on_heartbeat(self.m, hb(i, rtt=300), 100 + i), "healthy")
        self.assertEqual(cs.on_heartbeat(self.m, hb(3, rtt=300), 103), "degraded")

    def test_loss_counts_as_bad(self):
        for i in (1, 2, 3):
            state = cs.on_heartbeat(self.m, hb(i, loss=5.0), 100 + i)
        self.assertEqual(state, "degraded")

    def test_recover_needs_five_good(self):
        self.m.state = "degraded"
        for i in range(1, 5):
            self.assertEqual(cs.on_heartbeat(self.m, hb(i), 100 + i), "degraded")
        self.assertEqual(cs.on_heartbeat(self.m, hb(5), 105), "healthy")

    def test_one_good_heartbeat_resets_the_bad_count(self):
        cs.on_heartbeat(self.m, hb(1, rtt=300), 101); cs.on_heartbeat(self.m, hb(2, rtt=300), 102)
        cs.on_heartbeat(self.m, hb(3), 103)
        cs.on_heartbeat(self.m, hb(4, rtt=300), 104); cs.on_heartbeat(self.m, hb(5, rtt=300), 105)
        self.assertEqual(self.m.state, "healthy")

    def test_unreachable_after_30s_offline_after_90s(self):
        with tempfile.TemporaryDirectory() as d:
            st = cs.Store(os.path.join(d, "c.db"))
            self.m.last_seen = 1000.0
            st.upsert(self.m)
            self.assertEqual(cs.tick(st, 1029.0), [])
            self.assertEqual(cs.tick(st, 1031.0), [("m1", "healthy", "unreachable")])
            self.assertEqual(cs.tick(st, 1091.0), [("m1", "unreachable", "offline")])
            self.assertEqual(st.get("m1").state, "offline")

    def test_silence_is_noticed_within_30_to_32_seconds_at_the_real_intervals(self):
        # pins the whole chain: agent heartbeat every HB_EVERY_S, master check every TICK_S, threshold UNREACHABLE_S
        os.environ["TWINAX_CLUSTER_TEST"] = "1"
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
        os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
        import cluster, twinax_agent
        self.assertEqual(cs.UNREACHABLE_S, 30)
        with tempfile.TemporaryDirectory() as d:
            st = cs.Store(os.path.join(d, "c.db"))
            for offset in (0.0, 0.7, 1.9):                      # where the last heartbeat falls between two checks
                self.m.state, self.m.last_seen = "healthy", 1000.0
                st.upsert(self.m)
                now, seen = 1000.0 + offset, None
                while seen is None and now < 1100:
                    now += cluster.TICK_S
                    if cs.tick(st, now):
                        seen = now - 1000.0
                self.assertGreaterEqual(seen, 30)
                self.assertLessEqual(seen, 30 + cluster.TICK_S + offset)
        self.assertLessEqual(twinax_agent.HB_EVERY_S, 2.0)       # a slower heartbeat would make 30 s too tight

    def test_heartbeat_brings_offline_back(self):
        self.m.state = "offline"
        self.assertEqual(cs.on_heartbeat(self.m, hb(1), 100), "healthy")

    def test_draining_stays_draining(self):
        self.m.state = "draining"
        cs.on_heartbeat(self.m, hb(1, rtt=300), 100)
        self.assertEqual(self.m.state, "draining")

    def test_out_of_order_heartbeats_ignored(self):
        cs.on_heartbeat(self.m, hb(10, res={"ram_free_mb": 500}), 100)
        cs.on_heartbeat(self.m, hb(9, rtt=900, res={"ram_free_mb": 1}), 101)
        self.assertEqual(self.m.seq, 10)
        self.assertEqual(self.m.res["ram_free_mb"], 500)
        self.assertEqual(self.m.last_seen, 100)

    def test_restarted_agent_is_heard_again(self):
        cs.on_heartbeat(self.m, dict(hb(500), boot="a1"), 100)
        self.m.state = "offline"
        self.assertEqual(cs.on_heartbeat(self.m, dict(hb(1), boot="b2"), 200), "healthy")
        self.assertEqual(cs.on_heartbeat(self.m, dict(hb(1), boot="b2"), 201), "healthy")   # same boot, same seq: ignored
        self.assertEqual(self.m.last_seen, 200)

    def test_skew_flagged_over_2s(self):
        cs.on_heartbeat(self.m, hb(1, ts=97.0), 100.0)
        self.assertTrue(self.m.skew_flag)
        cs.on_heartbeat(self.m, hb(2, ts=101.5), 100.0)
        self.assertFalse(self.m.skew_flag)

    def test_pool_counts_healthy_and_degraded_only(self):
        def mem(i, state, ram, free, cpu, swap):
            return cs.Member(id=f"m{i}", name=f"m{i}", addr="", state=state, caps={"ram_mb": ram, "cpus": cpu, "disk_gb": 100, "swap_mb": swap},
                             res={"ram_free_mb": free, "disk_free_gb": 40})
        p = cs.pool([mem(1, "healthy", 32000, 20000, 8, 8000), mem(2, "degraded", 24000, 10000, 4, 2000),
                     mem(3, "offline", 64000, 64000, 16, 0), mem(4, "sleeping", 8000, 8000, 2, 0)])
        self.assertEqual((p["ram_mb"], p["ram_free_mb"], p["vcpu"], p["swap_mb"]), (56000, 30000, 12, 10000))
        self.assertEqual(p["members"], {"counted": 2, "excluded": 2})
        self.assertEqual(p["disk_gb"], 200)
        here = mem(5, "healthy", 32000, 20000, 8, 8000)
        here.caps["agent_port"] = 8492                                  # the agent beside the master: its host is counted once
        self.assertEqual(cs.pool([mem(1, "healthy", 32000, 20000, 8, 8000), here])["ram_mb"], 32000)

    def test_store_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.db")
            cs.Store(path).upsert(self.m)
            self.m.name = "renamed"; cs.Store(path).upsert(self.m)
            again = cs.Store(path).all()
            self.assertEqual([(x.id, x.name) for x in again], [("m1", "renamed")])


if __name__ == "__main__":
    unittest.main()

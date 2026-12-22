"""Effects 6 and 7 (owner 12-02, "build all, enhanced"): every device's node object carries its own memory wall
(usage.limit_mb), whichever builder and machine runs it, and how far its console record goes (console.next): read here
from the device's scope and this machine's recorder, from a member's agent report (mem_max_mb, rec_bytes) otherwise."""
import os, sys, tempfile, types, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
sys.path.insert(0, HERE)
import engineobj as eo
from test_engineobj import node, view, facts


class NodeObject(unittest.TestCase):
    V = view([node(1), node(2)], {})

    def test_a_device_built_here_gets_its_scopes_wall_and_its_record_length(self):
        f = facts(self.V, usage={"1": {"cpu_pct": 1, "mem_mb": 900, "uptime_s": 5}}, mem_max={"1": 1536}, rec_bytes={"1": 4096})
        n = eo.node_object(f, 1)
        self.assertEqual(n["usage"]["limit_mb"], 1536)
        self.assertEqual(n["console"]["next"], 4096)

    def test_a_device_an_agent_runs_gets_what_its_agent_reported(self):
        f = facts(self.V, remote={"2": {"state": "running", "mem_mb": 700, "mem_max_mb": 1280, "rec_bytes": 77}}, where={"2": "m2"})
        n = eo.node_object(f, 2)
        self.assertEqual((n["usage"]["limit_mb"], n["console"]["next"]), (1280, 77))

    def test_no_wall_and_no_record_say_nothing(self):
        f = facts(self.V, usage={"1": {"cpu_pct": 1, "mem_mb": 900, "uptime_s": 5}})
        n = eo.node_object(f, 1)
        self.assertNotIn("limit_mb", n["usage"])
        self.assertNotIn("next", n["console"])


def cg(**files):
    d = tempfile.mkdtemp()
    for k, v in files.items():
        open(os.path.join(d, k.replace("_", ".", 1)), "w").write(str(v) + "\n")
    return d


class MemWall(unittest.TestCase):
    """agent/memwall.py (review 12-02 item 2): the wall is min(memory.high, memory.max); the working set is memory.current
    less the inactive file cache once near the wall; both read from the same cgroup."""
    def test_page_cache_at_the_wall_is_not_the_device_using_it(self):
        import memwall
        d = cg(memory_max=1024 * memwall.MiB, memory_high="max", memory_current=1020 * memwall.MiB,
               memory_stat=f"anon 300\ninactive_file {700 * memwall.MiB}\n")
        self.assertEqual(memwall.read(d), (1024, 320))

    def test_memory_high_below_max_is_the_wall(self):
        import memwall
        d = cg(memory_max=2048 * memwall.MiB, memory_high=1024 * memwall.MiB, memory_current=900 * memwall.MiB,
               memory_stat=f"inactive_file 0\n")
        self.assertEqual(memwall.read(d), (1024, 900))

    def test_far_from_the_wall_memory_stat_is_never_read(self):
        import memwall
        d = cg(memory_max=1024 * memwall.MiB, memory_current=100 * memwall.MiB)       # no memory.stat at all
        self.assertEqual(memwall.read(d), (1024, 100))

    def test_no_wall(self):
        import memwall
        self.assertEqual(memwall.read(cg(memory_max="max", memory_current=5 * memwall.MiB)), (None, 5))


class AgentReports(unittest.TestCase):
    """Review 12-02 item 1: the wall is read once per unit life (both look ways keep it); a change of these figures alone
    never sends an immediate report."""
    def test_the_wall_is_read_once_per_unit_life_and_kept(self):
        import launcher, memwall
        d = cg(memory_max=1280 * memwall.MiB, memory_current=600 * memwall.MiB)
        fake = types.SimpleNamespace(usage={("L", 1): {}}, walls={})
        reads = []
        real = memwall.wall_of
        with __import__("unittest.mock").mock.patch.object(memwall, "wall_of", lambda p: reads.append(p) or real(p)):
            launcher.Launcher._mem_wall(fake, ("L", 1), 100.0, d, str(600 * memwall.MiB))
            launcher.Launcher._mem_wall(fake, ("L", 1), 100.0, d, str(610 * memwall.MiB))
            self.assertEqual(len(reads), 1)                               # same unit life: read once
            launcher.Launcher._mem_wall(fake, ("L", 1), 200.0, d, str(10 * memwall.MiB))
            self.assertEqual(len(reads), 2)                               # restarted: read again
        self.assertEqual((fake.usage[("L", 1)]["mem_max_mb"], fake.usage[("L", 1)]["wall_used_mb"]), (1280, 10))

    def test_a_sample_never_wipes_the_wall(self):
        import launcher
        fake = types.SimpleNamespace(usage={("L", 1): {"mem_max_mb": 1280}})
        launcher.Launcher._sample(fake, ("L", 1), {"MemoryCurrent": str(512 * 1048576)}, 100.0)   # the native look: no wall in it
        self.assertEqual(fake.usage[("L", 1)]["mem_max_mb"], 1280)

    def test_these_figures_ride_the_stats_cadence(self):
        src = open(os.path.join(HERE, "..", "..", "agent", "twinax_agent.py")).read()
        stat = src.split('stat = (', 1)[1].split(")", 1)[0]
        for k in ("mem_max_mb", "wall_used_mb", "rec_bytes"):
            self.assertIn(f'"{k}"', stat)


class Round2(unittest.TestCase):
    """Fable round 2: agent rows carry uptime (aged by the report) and time to ready (item 1); the fallback path gives no
    used figure near the wall (item 3); one failing source never loses the others' figures (item 4)."""
    def test_agent_rows_carry_uptime_aged_by_the_report_and_time_to_ready(self):
        from unittest.mock import patch
        with patch("os.makedirs"):
            import core
        got = core.device_extras("L", remote={"2": {"up_s": 30, "at": 100.0, "ready": 41.25, "rec_bytes": 9}}, now=110.0)
        self.assertEqual(got["2"]["uptime_s"], 40)                    # 30 s at the report, 10 s ago
        self.assertEqual(got["2"]["boot_s"], 41.2)

    def test_reports_that_cannot_be_read_never_fail_the_lab_view(self):
        from unittest.mock import patch
        with patch("os.makedirs"):
            import core
        self.assertEqual(core.device_extras("L", remote={"2": "not a row"}), {})

    def test_the_fallback_gives_no_used_figure_near_the_wall(self):
        import launcher
        fake = types.SimpleNamespace(usage={}, run=lambda cmd: (0, "Id=twinax-abcdef12-1.service\nActiveState=active\n"
                                     "MemoryCurrent=1000000000\nMemoryHigh=infinity\nMemoryMax=1073741824\n"
                                     "CPUUsageNSec=1\nActiveEnterTimestampMonotonic=1\n"), cgroup=None)
        fake._sample = lambda k, kv, now: launcher.Launcher._sample(fake, k, kv, now)
        launcher.Launcher.adopt(fake)
        u = fake.usage[("abcdef12", 1)]
        self.assertEqual(u["mem_max_mb"], 1024)
        self.assertIsNone(u["wall_used_mb"])                          # 954 of 1024 MB may be page cache: no figure


class LabRows(unittest.TestCase):
    def test_the_lab_rows_carry_the_agents_figures(self):
        from unittest.mock import patch
        with patch("os.makedirs"):
            import core
        import conrecm
        self.enterContext(patch.object(conrecm, "news_end", lambda lab, node, size: size))      # its own tests: test_conrecm News
        got = core.device_extras("L", remote={"2": {"mem_max_mb": 1280, "wall_used_mb": 700, "rec_bytes": 9, "mem_mb": 800, "cpu_pct": 12.5}})
        self.assertEqual(got["2"], {"wall_mb": 1280, "wall_used_mb": 700, "console_next": 9, "mem_mb": 800, "cpu_pct": 12.5})   # C1-03


if __name__ == "__main__":
    unittest.main()

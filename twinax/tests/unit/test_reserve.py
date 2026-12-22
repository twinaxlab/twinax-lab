"""A lab never saturates its host (docs/briefs/host-reserve.md): the wall's sizes, what it sets on a host and takes back,
how it is verified from the kernel's own table, the device units in it, and an OOM end said as such."""
import json, os, subprocess, sys, tempfile, threading, time, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
import reserve, launcher, caps, autoplace, statuspool
import clusterstate as cs
from test_launcher import Base, vpcs, vios, LAB

GB = 1024


def tree(root, high=None, top=None, swap=None, used=0, psi=0.0, outside=(), v2=True, anon=None, cache=0, inside=(), host=0, root_stat=None):
    """A control-group tree in a folder: the lab slice with these limits, and device groups left in system.slice."""
    os.makedirs(os.path.join(root, "system.slice"), exist_ok=True)
    if v2:
        open(os.path.join(root, "cgroup.controllers"), "w").write("cpu memory\n")
    s = os.path.join(root, reserve.SLICE)
    if top is not None:
        os.makedirs(s, exist_ok=True)
        for name, v in (("memory.max", top), ("memory.high", high), ("memory.swap.max", swap)):
            open(os.path.join(s, name), "w").write(f"{v * 1048576 if isinstance(v, int) else v}\n")
        open(os.path.join(s, "memory.current"), "w").write(f"{(used + cache) * 1048576}\n")
        if anon is not None:                                                     # the kernel's split: anon, shmem, kernel, file cache
            open(os.path.join(s, "memory.stat"), "w").write(f"anon {anon << 20}\nfile {cache << 20}\nkernel {(used - anon) << 20}\nshmem 0\n")
        open(os.path.join(s, "memory.pressure"), "w").write(f"some avg10={psi:.2f} avg60=0.00 avg300=0.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        open(os.path.join(s, "cpu.pressure"), "w").write("some avg10=1.00 avg60=0.00 avg300=0.00 total=1\n")
    for where, names in (("system.slice", outside), (reserve.SLICE, inside)):
        for name in names:
            os.makedirs(os.path.join(root, where, name))
            open(os.path.join(root, where, name, "cgroup.events"), "w").write("populated 1\nfrozen 0\n")
    if v2:                                    # the root group: the lab's figures plus the host's own `host` MB of anon
        lab_anon = anon or 0
        open(os.path.join(root, "memory.stat"), "w").write(root_stat if root_stat is not None else
            f"anon {(lab_anon + host) << 20}\nfile {cache << 20}\nkernel {(used - lab_anon if anon is not None else 0) << 20}\nshmem 0\n")
    return root


def mem(avail, total=16 * GB):
    """A read() whose /proc/meminfo says this much is available; every other file is the real read."""
    return lambda p: f"MemTotal: {total << 10} kB\nMemAvailable: {avail << 10} kB\n" if p == "/proc/meminfo" else reserve._read(p)


class Sizes(unittest.TestCase):
    def test_the_reserve_is_the_larger_of_one_and_a_half_gib_and_ten_percent_and_one_core(self):
        p = reserve.plan(32 * GB, 8)
        self.assertEqual((p["reserve_mb"], p["reserve_cpus"]), (3276, 1))
        self.assertEqual((p["high_mb"], p["max_mb"], p["swap_mb"], p["quota_pct"]), (32768 - 2 * 3276, 32768 - 3276 * 3 // 2, 1638, 700))
        p = reserve.plan(8 * GB, 4)
        self.assertEqual((p["reserve_mb"], p["high_mb"], p["max_mb"], p["quota_pct"]), (1536, 8192 - 3072, 8192 - 2304, 300))

    def test_a_tiny_machine_still_gives_labs_something_and_one_cpu_keeps_its_cpu(self):
        p = reserve.plan(2 * GB, 1)
        self.assertEqual((p["high_mb"], p["reserve_cpus"], p["quota_pct"]), (256, 0, 100))
        self.assertGreater(p["max_mb"], p["high_mb"])


class Apply(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.units, self.lib = os.path.join(self.d, "etc"), os.path.join(self.d, "lib")
        os.makedirs(self.lib)
        for u in ("twinax-agent.service", "twinax-console.service"):         # the agent's units are installed here; twinax is not
            open(os.path.join(self.lib, u), "w").write("[Service]\n")
        self.root = tree(os.path.join(self.d, "cg"))
        self.sysctl = {os.path.join(self.d, "min_free"): "67584", os.path.join(self.d, "wsf"): "10"}
        for p, v in self.sysctl.items():
            open(p, "w").write(v + "\n")
        self.cmds = []

    def apply(self, ram=16 * GB, cpus=4, **kw):
        with patch.object(reserve, "_sysctl_plan", lambda r, read: {p: (int(open(p).read()), {"min_free": 262144, "wsf": 200}[os.path.basename(p)])
                                                                    for p in self.sysctl if int(open(p).read()) < {"min_free": 262144, "wsf": 200}[os.path.basename(p)]}):
            return reserve.apply(ram, cpus, run=lambda c, **k: self.cmds.append(c) or (0, ""), units=self.units, dirs=(self.units, self.lib),
                                 state=os.path.join(self.d, "state.json"), root=self.root, off=self.off, **kw)

    @property
    def off(self):
        return os.path.join(self.d, "off")

    def undo(self, **kw):
        put = kw.pop("put", lambda p, v: None)
        return reserve.undo(run=lambda c, **k: self.cmds.append(c) or (0, ""), put=put, state=os.path.join(self.d, "state.json"),
                            root=self.root, units=self.units, off=self.off, **kw)

    def test_it_sets_the_slice_the_control_path_and_the_kernel_values_from_this_machines_own_figures(self):
        got = self.apply()
        p = reserve.plan(16 * GB, 4)
        lim = open(os.path.join(self.units, "twinaxlab.slice.d", reserve.DROPIN)).read()
        for want in (f"MemoryHigh={p['high_mb']}M", f"MemoryMax={p['max_mb']}M", f"MemorySwapMax={p['swap_mb']}M", "CPUWeight=50", "CPUQuota=300%"):
            self.assertIn(want, lim)
        self.assertTrue(os.path.exists(os.path.join(self.units, "twinaxlab.slice")))
        self.assertIn("MemoryMin=128M", open(os.path.join(self.units, "twinax-agent.service.d", reserve.DROPIN)).read())
        self.assertIn("CPUWeight=200", open(os.path.join(self.units, "twinax-console.service.d", reserve.DROPIN)).read())
        self.assertIn("MemoryMin=256M", open(os.path.join(self.units, "system.slice.d", reserve.DROPIN)).read())   # 128 + 128
        self.assertEqual(open(os.path.join(self.d, "min_free")).read(), "262144")
        self.assertEqual(self.cmds, [["systemctl", "daemon-reload"], ["systemctl", "start", "twinaxlab.slice"]])
        self.assertTrue(got["did"])

    def test_again_changes_nothing_and_a_new_ram_size_is_followed(self):
        self.apply()
        os.makedirs(os.path.join(self.root, reserve.SLICE))
        self.cmds.clear()
        self.assertEqual(self.apply()["did"], [])
        self.assertEqual(self.cmds, [])                                    # nothing written, nothing reloaded
        self.apply(ram=32 * GB)
        self.assertIn(f"MemoryMax={reserve.plan(32 * GB, 4)['max_mb']}M", open(os.path.join(self.units, "twinaxlab.slice.d", reserve.DROPIN)).read())
        self.assertIn(["systemctl", "daemon-reload"], self.cmds)

    def test_undo_takes_back_everything_and_puts_the_values_found_first_back(self):
        self.apply()
        self.apply(ram=32 * GB)                                            # a second apply never forgets the original values
        st = os.path.join(self.d, "state.json")
        put = []
        out = self.undo(put=lambda p, v: put.append((os.path.basename(p), v)))
        self.assertEqual(sorted(put), [("min_free", 67584), ("wsf", 10)])
        self.assertEqual(os.listdir(self.units) if os.path.isdir(self.units) else [], [])     # every file and folder it made is gone
        self.assertFalse(os.path.exists(st))
        self.assertTrue(out)

    def test_a_slice_file_it_did_not_write_is_left_and_overridden_by_its_drop_in(self):
        os.makedirs(self.units)
        theirs = os.path.join(self.units, "twinaxlab.slice")
        open(theirs, "w").write("[Slice]\nMemoryMax=1G\n")                 # the workstation's stopgap (tools/host-reserve.sh)
        self.apply()
        self.undo()
        self.assertEqual(open(theirs).read(), "[Slice]\nMemoryMax=1G\n")

    def test_undo_holds_the_periodic_apply_does_nothing_until_apply_by_hand(self):
        """Review 1, item 3: the agent's and the master's periodic apply never sets again what an undo took back."""
        self.apply()
        self.undo(mark=True)                                               # the command by hand
        self.cmds.clear()
        got = self.apply()
        self.assertTrue(got["off"])
        self.assertIn("turned off by hand", got["wall"]["why"])           # review 2, item 1: the off state says why
        self.assertFalse(os.path.exists(os.path.join(self.units, "twinaxlab.slice.d", reserve.DROPIN)))
        self.assertEqual(self.cmds, [])
        self.apply(force=True)                                             # `reserve apply` by hand
        self.assertTrue(os.path.exists(os.path.join(self.units, "twinaxlab.slice.d", reserve.DROPIN)))
        self.assertFalse(os.path.exists(self.off))

    def test_undo_without_its_state_file_still_removes_every_file_that_carries_its_mark(self):
        self.apply()
        os.remove(os.path.join(self.d, "state.json"))                       # lost, or never written (a full disk)
        out = self.undo()
        self.assertEqual(os.listdir(self.units) if os.path.isdir(self.units) else [], [])
        self.assertEqual(len(out), 5)                                       # fragment, slice, system.slice, two control units

    def test_undo_is_refused_while_devices_run_in_the_slice_unless_it_stops_them(self):
        """Review 1, item 2: older code cannot see a device in the slice and would start it a second time."""
        self.apply()
        tree(self.root, inside=("twinax-9858adcd-2.service", "twinax-1-9858adcd-3.scope"))
        with self.assertRaises(reserve.Busy) as e:
            self.undo()
        self.assertIn("--stop-devices", str(e.exception))
        self.assertTrue(os.path.exists(os.path.join(self.units, "twinaxlab.slice.d", reserve.DROPIN)))    # nothing taken back
        def run(c, **k):                                                   # a stop that works: their last processes go
            self.cmds.append(c)
            if c[:2] == ["systemctl", "stop"]:
                for u in c[3:]:
                    open(os.path.join(self.root, reserve.SLICE, u, "cgroup.events"), "w").write("populated 0\n")
            return 0, ""
        out = reserve.undo(run=run, put=lambda p, v: None, state=os.path.join(self.d, "state.json"), root=self.root, units=self.units,
                           off=self.off, stop_devices=True, sleep=lambda s: None)
        self.assertIn(["systemctl", "stop", "--no-block", "twinax-1-9858adcd-3.scope", "twinax-9858adcd-2.service"], self.cmds)
        self.assertEqual(out[:2], ["stopped twinax-1-9858adcd-3.scope", "stopped twinax-9858adcd-2.service"])    # review 2, item 3
        self.assertFalse(os.path.exists(os.path.join(self.units, "twinaxlab.slice.d", reserve.DROPIN)))

    def test_a_joint_stop_refused_whole_stops_them_one_by_one(self):
        """Part 8 step 4 (seen on systemd 262): one unit gone between the listing and the stop -> nothing was enqueued."""
        self.apply()
        tree(self.root, inside=("twinax-1-9858adcd-3.scope", "twinax-9858adcd-2.service"))
        def run(c, **k):
            self.cmds.append(c)
            if c[:3] == ["systemctl", "stop", "--no-block"] and len(c) > 4:
                return 5, "Failed to enqueue jobs: Unit twinax-1-9858adcd-3.scope not loaded."
            if c[:2] == ["systemctl", "stop"]:
                open(os.path.join(self.root, reserve.SLICE, c[-1], "cgroup.events"), "w").write("populated 0\n")
            return 0, ""
        out = reserve.undo(run=run, put=lambda p, v: None, state=os.path.join(self.d, "state.json"), root=self.root, units=self.units,
                           off=self.off, stop_devices=True, sleep=lambda s: None)
        self.assertIn(["systemctl", "stop", "--no-block", "twinax-9858adcd-2.service"], self.cmds)
        self.assertEqual(out[:2], ["stopped twinax-1-9858adcd-3.scope", "stopped twinax-9858adcd-2.service"])

    def test_a_stop_that_did_not_end_them_takes_nothing_back(self):
        """Review 2, item 4: a scope slow to end; undo printed success with a device still in the slice."""
        self.apply()
        tree(self.root, inside=("twinax-1-9858adcd-3.scope",))
        t = [0.0]
        with self.assertRaises(reserve.Busy):
            self.undo(stop_devices=True, mark=True, wait_s=5, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertTrue(os.path.exists(os.path.join(self.units, "twinaxlab.slice.d", reserve.DROPIN)))
        self.assertFalse(os.path.exists(self.off))

    def test_a_package_removal_leaves_no_mark_and_a_new_install_sets_the_wall(self):
        """Review 2, item 1: the mark is the by-hand command's only; removal then a new install brings the wall back."""
        self.apply()
        self.undo()
        self.assertFalse(os.path.exists(self.off))
        self.assertFalse(self.apply().get("off"))
        self.assertTrue(os.path.exists(os.path.join(self.units, "twinaxlab.slice.d", reserve.DROPIN)))

    def test_the_slow_down_line_comes_back_when_the_runtime_switch_is_removed(self):
        """Review 2, item 6: rm of the switch left the lab throttled, and the wall read "does not have the limits"."""
        p = reserve.plan(16 * GB, 4)
        tree(self.root, high=p["high_mb"] - 3000, top=p["max_mb"], swap=p["swap_mb"])
        put = []
        got = self.apply(put=lambda f, v: put.append((f, v)), switch=os.path.join(self.d, "no-switch"))
        self.assertIn((os.path.join(self.root, reserve.SLICE, "memory.high"), p["high_mb"] * 1048576), put)
        self.assertTrue(any("slow-down line back" in d for d in got["did"]))
        put.clear()
        open(os.path.join(self.d, "switch"), "w").close()
        self.apply(put=lambda f, v: put.append((f, v)), switch=os.path.join(self.d, "switch"))
        self.assertNotIn(os.path.join(self.root, reserve.SLICE, "memory.high"), [f for f, _ in put])   # the switch on: left lowered

    def test_a_state_file_that_cannot_be_written_never_costs_the_wall(self):
        """Review 1, item 8: a full disk at boot still gives the slice, started."""
        real = reserve._write
        def write(path, text):
            if path.endswith("state.json"):
                raise OSError(28, "No space left on device")
            real(path, text)
        got = self.apply(write=write)
        self.assertIn(["systemctl", "start", "twinaxlab.slice"], self.cmds)
        self.assertTrue(any("state file" in d for d in got["did"]))

    def test_two_writers_never_share_a_temporary_name(self):
        seen = []
        real = os.replace
        with patch.object(reserve.os, "replace", lambda a, b: seen.append(a) or real(a, b)):
            reserve._write(os.path.join(self.d, "x.conf"), "1")
        self.assertTrue(seen[0].endswith(f".tmp{os.getpid()}"))

    def test_a_machine_without_the_unified_tree_gets_nothing_written_and_says_why(self):
        root = tree(os.path.join(self.d, "v1"), v2=False)
        got = reserve.apply(16 * GB, 4, run=lambda c, **k: self.cmds.append(c) or (0, ""), units=self.units, state=os.path.join(self.d, "s"), root=root,
                            off=self.off)
        self.assertFalse(os.path.exists(self.units))
        self.assertIn("cgroup v2", got["wall"]["why"])


class Verified(unittest.TestCase):
    """The wall is read from the kernel's own table, never assumed from what was written."""
    def state(self, avail=15000, dynamic=False, **kw):
        p = reserve.plan(16 * GB, os.cpu_count())
        args = {"high": p["high_mb"], "top": p["max_mb"], "swap": p["swap_mb"]}
        args.update(kw)
        return reserve.wall_state(16 * GB, root=tree(tempfile.mkdtemp(), **args), read=mem(avail), dynamic=dynamic)

    def test_in_place(self):
        w = self.state(used=3000, anon=2900)
        self.assertTrue(w["ok"], w["why"])
        self.assertEqual((w["used_mb"], w["anon_mb"], w["tight"]), (3000, 2900, False))

    def test_a_swap_limit_of_max_is_said_as_what_it_is(self):
        """Audit M-56: memory.swap.max reading "max" was said as "set by hand, or for another RAM size". It is still not a
        wall (labs could take the reserve through compressed swap), and the sentence now says why."""
        w = self.state(used=3000, anon=2900, swap="max")
        self.assertFalse(w["ok"])
        self.assertIn("swap is not limited", w["why"])

    def test_not_a_wall_while_the_hosts_own_programs_eat_into_the_reserve(self):
        """Review 1, item 1 (as measured in review 2, item 5): the host's own anon + shmem + kernel, the root group's less
        the slice's, against R. Never from MemAvailable."""
        p = reserve.plan(16 * GB, os.cpu_count())
        self.assertTrue(self.state(anon=2000, used=2000, host=p["reserve_mb"])["ok"])
        w = self.state(anon=2000, used=2000, host=p["reserve_mb"] + 200)
        self.assertFalse(w["ok"])
        self.assertIn("own programs use more than its reserve", w["why"])

    def idle_host(self, total_kb, avail_kb, root_stat):
        """A live host as the lead read it (2026-11-27, no devices), its wall as apply() would set it."""
        total = total_kb // 1024
        p = reserve.plan(total, os.cpu_count())
        read = lambda f: f"MemTotal: {total_kb} kB\nMemAvailable: {avail_kb} kB\n" if f == "/proc/meminfo" else reserve._read(f)
        root = tree(tempfile.mkdtemp(), high=p["high_mb"], top=p["max_mb"], swap=p["swap_mb"], anon=0, used=0, root_stat=root_stat)
        return reserve.wall_state(total, root=root, read=read, dynamic=False), p

    HP = (32535520, 28498396, f"anon 1527410688\nfile {21516428 << 10}\nshmem {1205116 << 10}\n")    # server-1; kernel not read
    MAC = (8032340, 7461724, "anon 130920448\nfile 0\nshmem 0\n")                                  # member-mac; shmem, kernel not read

    def test_both_live_hosts_idle_have_their_wall_and_lose_it_when_their_own_anon_passes_the_reserve(self):
        """Review 2, item 5, confirmed on the hosts: MemTotal - MemAvailable is 3.94 GB on server-1 (above R = 3.18 GB:
        the old rule said not ok on an idle host), while its own anon is 1.46 GB and shmem 1.15 GB."""
        for total, avail, stat in (self.HP, self.MAC):
            w, p = self.idle_host(total, avail, stat)
            self.assertTrue(w["ok"], w["why"])
            low, _ = self.idle_host(total, avail - (total // 1024 // 64 + total // 25) // 1, stat)   # apply() raises the kernel's
            self.assertTrue(low["ok"], low["why"])                                                 # own reserve: still in place
            more = stat.replace(stat.split()[1], str(int(stat.split()[1]) + (p["reserve_mb"] << 20)), 1)
            w, _ = self.idle_host(total, avail, more)
            self.assertFalse(w["ok"])
            self.assertIn("own programs use more than its reserve", w["why"])

    def test_idle_hp_server_with_its_kernel_memory_is_in_place_reclaimable_slab_is_not_counted(self):
        """The lead's reading of idle server-1's root memory.stat (2026-11-27): anon + shmem + kernel = 3247 MB is above
        R = 3177 MB, but 556 MB of the kernel's part is reclaimable slab, given back under pressure like the file cache."""
        stat = (f"anon {1460 << 20}\nfile {21516428 << 10}\nkernel {610 << 20}\nshmem {1177 << 20}\n"
                f"slab_reclaimable 582902776\nslab_unreclaimable {13 << 20}\n")
        w, p = self.idle_host(32535520, 28498396, stat)
        self.assertTrue(w["ok"], w["why"])
        self.assertEqual((w["host_mb"], p["reserve_mb"]), (2691, 3177))                    # about 490 MB of margin
        w, _ = self.idle_host(32535520, 28498396, stat.replace(f"anon {1460 << 20}", f"anon {(1460 + 500) << 20}"))
        self.assertFalse(w["ok"])                                                         # its own anon grows past R
        self.assertIn("own programs use more than its reserve", w["why"])

    def test_the_off_mark_says_why(self):
        off = os.path.join(tempfile.mkdtemp(), "off")
        open(off, "w").close()
        p = reserve.plan(16 * GB, os.cpu_count())
        w = reserve.wall_state(16 * GB, root=tree(tempfile.mkdtemp(), high=p["high_mb"], top=p["max_mb"], swap=p["swap_mb"]), read=mem(15000), off=off)
        self.assertEqual((w["ok"], w["why"]), (False, "the memory wall for labs was turned off by hand (reserve undo); `reserve apply` sets it again"))

    def test_a_wall_seen_not_in_place_is_held_a_minute_for_the_card(self):
        """Review 2, item 2: near its reserve a host flips every look; the card says one thing for a minute."""
        h = reserve.Hold()
        self.assertTrue(h({"ok": True}, 0)["ok"])
        self.assertFalse(h({"ok": False, "why": "x"}, 10)["ok"])
        self.assertFalse(h({"ok": True}, 12)["ok"])
        self.assertIn("x", h({"ok": True}, 69)["why"])
        self.assertTrue(h({"ok": True}, 71)["ok"])

    def test_the_file_cache_is_not_counted_as_used_and_does_not_make_it_tight(self):
        """Review 1, item 6: a disk-busy lab fills the cache up to the slow-down line; that is not tight and not used."""
        p = reserve.plan(16 * GB, os.cpu_count())
        w = self.state(anon=1000, used=1200, cache=p["high_mb"] - 1200)
        self.assertEqual((w["used_mb"], w["tight"]), (1200, False))
        self.assertTrue(self.state(anon=p["high_mb"], used=p["high_mb"])["tight"])

    def test_a_lowered_slow_down_line_is_the_wall_only_while_the_runtime_line_is_on(self):
        p = reserve.plan(16 * GB, os.cpu_count())
        self.assertFalse(self.state(high=p["high_mb"] - 2000, anon=0, used=0)["ok"])
        self.assertTrue(self.state(high=p["high_mb"] - 2000, anon=0, used=0, dynamic=True)["ok"])

    def test_not_there_wrong_size_and_devices_outside_are_each_not_a_wall(self):
        self.assertIn("not set up", reserve.wall_state(16 * GB, root=tree(tempfile.mkdtemp()), read=mem(15000))["why"])
        self.assertIn("does not have the limits", self.state(top=9000)["why"])
        self.assertIn("swap is not limited", self.state(swap="max")["why"])               # labs could eat the reserve through compressed swap
        w = self.state(outside=("twinax-9858adcd-2.service", "twinax-1-9858adcd-3.scope", "twinax-agent.service"))
        self.assertFalse(w["ok"])
        self.assertIn("2 devices", w["why"])
        p = reserve.plan(16 * GB, os.cpu_count())
        w = reserve.wall_state(16 * GB, root=tree(tempfile.mkdtemp(), high=p["high_mb"], top=p["max_mb"], swap=p["swap_mb"]), extra_outside=1,
                               read=mem(15000), dynamic=False)
        self.assertIn("1 device started", w["why"])                                # an EVE device the master knows of

    def test_tight_from_the_slices_own_pressure_or_its_use_at_the_slow_down_line(self):
        self.assertTrue(self.state(psi=25.0)["tight"])
        p = reserve.plan(16 * GB, os.cpu_count())
        self.assertTrue(self.state(used=p["high_mb"], anon=p["high_mb"])["tight"])

    def test_the_card_says_tight_with_the_largest_devices_or_why_there_is_no_wall(self):
        self.assertIsNone(reserve.note({"ok": True, "tight": False}))
        said = reserve.note({"ok": True, "tight": True}, reserve.largest([{"name": "R1", "mem_mb": 3100}, {"name": "SW", "mem_mb": 400},
                                                                          {"node": 4, "mem_mb": None}]))
        self.assertIn("host tight", said)
        self.assertIn("R1 3.0 GB, SW 400 MB", said)
        self.assertEqual(reserve.note({"ok": False, "why": "the memory wall for labs is not set up on this machine"}),   # owner 12-03:
                         "Labs on this machine have no memory limit right now: it is not set up yet.")               # one plain sentence


OOM_WALL = ("Memory cgroup out of memory: Killed process 4242 (qemu-system-x86) total-vm:5000000kB",
            "oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=/,mems_allowed=0,oom_memcg=/twinaxlab.slice,"
            "task_memcg=/twinaxlab.slice/twinax-9858adcd-2.service,task=qemu-system-x86,pid=4242,uid=0")


class OomCause(unittest.TestCase):
    def test_which_limit_ended_the_device(self):
        self.assertEqual(reserve.oom_cause(OOM_WALL, "twinax-9858adcd-2.service"), "wall")
        own = "oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=/,mems_allowed=0,oom_memcg=/twinaxlab.slice/twinax-9858adcd-2.service,task_memcg=/twinaxlab.slice/twinax-9858adcd-2.service,task=qemu,pid=1,uid=0"
        self.assertEqual(reserve.oom_cause([own], "twinax-9858adcd-2.service"), "own")
        # the kernel's real line for a whole-machine OOM (mm/oom_kill.c dump_oom_summary): `global_oom`, no oom_memcg= (review 1, item 5)
        host = "oom-kill:constraint=CONSTRAINT_NONE,nodemask=(null),cpuset=/,mems_allowed=0,global_oom,task_memcg=/system.slice/twinax-1-9858adcd-3.scope,task=qemu,pid=1,uid=0"
        self.assertEqual(reserve.oom_cause([host], "twinax-1-9858adcd-3.scope"), "host")
        self.assertIsNone(reserve.oom_cause(OOM_WALL, "twinax-9858adcd-3.service"))      # another device was the one ended
        self.assertIsNone(reserve.oom_cause([host], "twinax-9858adcd-2.service"))
        self.assertIn("memory wall", reserve.oom_sentence("wall"))


class Units(Base):
    """The agent's devices: in the lab slice, read from both slices, and an OOM end said as such."""
    def test_a_device_starts_in_the_lab_slice_when_the_machine_has_its_wall(self):
        L = self.launcher()
        L.lab_slice = lambda: "twinaxlab.slice"
        L.reconcile([vpcs()])
        self.assertIn("--slice=twinaxlab.slice", self.host.units["twinax-9858adcd-1"]["cmd"])
        L2 = self.launcher()
        self.host.units.clear()
        L2.reconcile([vpcs()])
        self.assertFalse(any(a.startswith("--slice") for a in self.host.units["twinax-9858adcd-1"]["cmd"]))   # no wall: as before
        self.assertIn("--slice=twinaxlab.slice", launcher.unit_command(vios(), "/wd", ["qemu"], slice_="twinaxlab.slice"))

    def test_devices_in_the_wall_and_ones_started_before_it_are_both_seen(self):
        sysd = os.path.join(self.tmp, "cg", "system.slice")
        for where, name in ((sysd, "twinax-9858adcd-2.service"), (os.path.join(self.tmp, "cg", reserve.SLICE), "twinax-9858adcd-3.service")):
            os.makedirs(os.path.join(where, name))
            open(os.path.join(where, name, "cgroup.events"), "w").write("populated 1\nfrozen 1\n")
            open(os.path.join(where, name, "cpu.stat"), "w").write("usage_usec 5\n")
        L = self.launcher()
        L.cgroup = sysd
        self.assertEqual(sorted(L.adopt()), [("9858adcd", 2), ("9858adcd", 3)])
        self.assertEqual((L.usage[("9858adcd", 2)]["walled"], L.usage[("9858adcd", 3)]["walled"]), (False, True))
        self.assertTrue(L._kernel_frozen((LAB, 3)))                                 # the freeze verb finds it in the wall too

    def end(self, lines):
        L = self.launcher()
        L.reconcile([vpcs()])
        real = self.host.run
        self.host.units.clear()                                                      # its unit is gone
        L.run = L.oom_look.run = lambda c: (0, "\n".join(lines)) if c[0] == "journalctl" else (0, "running\n") if list(c) == ["systemctl", "is-system-running"] else real(c)
        L.reconcile([vpcs()])
        return L

    def test_the_end_is_said_first_and_the_memory_reason_after(self):
        """Review 1, item 7: the failed state does not wait for the journal; the reason follows."""
        wall = [l.replace("twinax-9858adcd-2", "twinax-9858adcd-1") for l in OOM_WALL]
        later = []
        L = self.launcher()
        L._later = lambda fn, *a: later.append((fn, a))
        L.reconcile([vpcs()])
        real = self.host.run
        self.host.units.clear()
        L.run = L.oom_look.run = lambda c: (0, "\n".join(wall)) if c[0] == "journalctl" else (0, "running\n") if list(c) == ["systemctl", "is-system-running"] else real(c)
        L.reconcile([vpcs()])
        self.assertIn("stopped on its own", self.states(L)[(LAB, 1)][1])
        fn, a = later[0]
        fn(*a)
        self.assertIn("memory wall", self.states(L)[(LAB, 1)][1])

    def test_a_device_the_kernel_ended_at_the_wall_is_said_so_and_reported_as_such(self):
        wall = [l.replace("twinax-9858adcd-2", "twinax-9858adcd-1") for l in OOM_WALL]
        L = self.end(wall)
        st, why = self.states(L)[(LAB, 1)]
        self.assertEqual(st, "failed")
        self.assertIn("ended by the memory wall for labs", why)
        self.assertNotIn("on its own", why)
        self.assertEqual(L.report()[0]["oom"], "wall")
        L = self.end([])                                                             # no OOM line: an ordinary end, as before
        self.assertIn("stopped on its own", self.states(L)[(LAB, 1)][1])
        self.assertNotIn("oom", L.report()[0])


class Caps(unittest.TestCase):
    def test_caps_carry_the_reserve_and_the_wall_and_every_heartbeat_the_wall_now(self):
        w = {"ok": True, "why": "", "tight": False}
        with patch.object(reserve, "wall_state", lambda *a, **k: w):
            got = caps.probe()
            self.assertEqual(got["reserve_mb"], reserve.reserve_mb(got["ram_mb"]))
            self.assertEqual(got["reserve_cpus"], 1 if (os.cpu_count() or 1) > 1 else 0)
            self.assertIs(got["wall"], w)
            self.assertIs(caps.resources()["wall"], w)


class Placement(unittest.TestCase):
    def test_placement_keeps_the_reserve_and_never_places_past_the_wall(self):
        m = {"free_mb": 20000, "total_mb": 32 * GB, "caps": {"reserve_mb": 3276}}
        self.assertEqual(autoplace.budget(m), 20000 - 3276)
        m["wall"] = {"ok": True, "max_mb": 27000, "used_mb": 26000}
        self.assertEqual(autoplace.budget(m), 1000)


class StatusTiles(unittest.TestCase):
    def test_a_tight_machine_tile_names_its_largest_devices(self):
        base = {"cpus": 4, "cpu_pct": 1, "load": [0], "ksm": None, "mem_total_mb": 8000, "mem_used_mb": 1, "disk_total_gb": 1, "disk_used_gb": 0,
                "swap_total_mb": 0, "swap_used_mb": 0, "running": [], "wall": {"ok": True, "tight": False}}
        sat = cs.Member(id="s1", name="sat", addr="", state="healthy", caps={"ram_mb": 16000}, res={"wall": {"ok": True, "tight": True}}, last_seen=0)
        reports = {"s1": {"running": [{"lab": LAB, "node": 2, "state": "running", "mem_mb": 3000}]}}
        got = statuspool.pooled(base, [sat], reports, "master", lambda lab, node: {"name": "R2"})
        tiles = {t["id"]: t for t in got["cluster"]["machines"]}
        self.assertIn("R2 2.9 GB", tiles["s1"]["wall_note"])
        self.assertIsNone(tiles["master"]["wall_note"])


class Agent(unittest.TestCase):
    def test_the_card_line_names_the_largest_devices_by_their_names_and_goes_with_every_beat(self):
        import twinax_agent
        a = twinax_agent.Agent.__new__(twinax_agent.Agent)
        a.launcher = type("L", (), {"usage": {("9858adcd", 2): {"mem_mb": 3000}, ("9858adcd", 3): {"mem_mb": 100}}})()
        a.desired = {"devices": [{"lab": LAB, "node": 2, "name": "R2"}]}
        said = a.wall_note({"wall": {"ok": True, "tight": True}})
        self.assertIn("R2 2.9 GB, node 3 100 MB", said)
        self.assertIsNone(a.wall_note({"wall": {"ok": True, "tight": False}}))
        self.assertIsNone(a.wall_note({}))                                         # an older figure set: nothing said


class RuntimeLine(unittest.TestCase):
    """Review 1, item 1: the slow-down line lowered while the host's own programs leave less than the reserve. Built,
    and OFF until the PSI-versus-MemoryHigh bench (tools/bench-reserve-psi.py) decides."""
    def test_off_by_default_and_on_it_follows_what_the_host_leaves(self):
        p = reserve.plan(16 * GB, os.cpu_count())
        root = tree(tempfile.mkdtemp(), high=p["high_mb"], top=p["max_mb"], swap=p["swap_mb"], anon=4000, used=4000)
        put = []
        sw = os.path.join(root, "switch")
        self.assertIsNone(reserve.tick(root=root, read=mem(5000), put=lambda f, v: put.append(v), switch=sw))
        open(sw, "w").close()
        got = reserve.tick(root=root, read=mem(5000), put=lambda f, v: put.append((f, v)), switch=sw)
        self.assertEqual(got, 4000 + 5000 - p["reserve_mb"])
        self.assertEqual(put, [(os.path.join(root, reserve.SLICE, "memory.high"), got * 1048576)])
        self.assertEqual(reserve.dynamic_high(p, 0, 100000), p["high_mb"])     # never above the static line
        self.assertEqual(reserve.dynamic_high(p, 0, 0), 256)                    # never under 256 MB


class OomLook(unittest.TestCase):
    """Review 1, item 7: an ordinary crash reads two counters, not the journal; a moved counter reads it once (2 s cap)."""
    def test_the_journal_is_read_only_when_the_kill_counters_moved(self):
        root = tree(tempfile.mkdtemp(), high=1, top=2, swap=0)
        vm = {"n": 3}
        read = lambda p: f"oom_kill {vm['n']}\n" if p == "/proc/vmstat" else reserve._read(p)
        calls = []
        def run(cmd):
            calls.append(cmd)
            return 0, f"{1000.5} host kernel: {OOM_WALL[1]}\n"
        look = reserve.OomLook(run=run, root=root, read=read, clock=lambda: 900.0)
        self.assertEqual(reserve.device_oom("twinax-9858adcd-2.service", 950.0, look=look)[0], None)
        self.assertEqual(calls, [])                                           # nothing moved: no program started
        vm["n"] = 4
        self.assertEqual(reserve.device_oom("twinax-9858adcd-2.service", 950.0, look=look)[0], "wall")
        self.assertEqual(reserve.device_oom("twinax-9858adcd-2.service", 1100.0, look=look)[0], None)    # a later boot of it
        self.assertEqual(len(calls), 1)
        self.assertIn("short-unix", calls[0])
        self.assertEqual(reserve.kernel_lines.__defaults__[0], reserve._run2)


class AgentWall(unittest.TestCase):
    def test_the_agent_sets_the_wall_says_why_not_and_its_command_takes_it_back(self):
        import twinax_agent, io, contextlib
        a = twinax_agent.Agent.__new__(twinax_agent.Agent)
        with patch.object(reserve, "apply", lambda: {"did": ["lab wall: ..."], "wall": {"ok": False, "why": "the memory wall for labs is not set up on this machine"}}):
            with self.assertLogs("twinax-agent", level="INFO") as said:
                self.assertFalse(a.set_wall()["ok"])
        self.assertTrue(any("not set up" in l for l in said.output))
        out = io.StringIO()
        with patch.object(reserve, "undo", lambda stop_devices=False, mark=False: ["stopped twinax-9858adcd-2.service", "/etc/systemd/system/twinaxlab.slice.d/50-twinax-reserve.conf"]), contextlib.redirect_stdout(out):
            self.assertEqual(twinax_agent.main(["reserve", "undo"]), 0)
        self.assertIn("50-twinax-reserve.conf", out.getvalue())
        self.assertIn("stopped twinax-9858adcd-2.service\n", out.getvalue())     # every unit stopped, on its own line
        def busy(stop_devices=False, mark=False):
            if not stop_devices:
                raise reserve.Busy(["twinax-9858adcd-2.service"])
            return ["x"]
        err = io.StringIO()
        with patch.object(reserve, "undo", busy), contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(twinax_agent.main(["reserve", "undo"]), 1)          # refused: the deploy's undo stops there
            self.assertEqual(twinax_agent.main(["reserve", "undo", "--stop-devices"]), 0)
        self.assertIn("--stop-devices", err.getvalue())

    def test_a_package_removal_leaves_no_mark_and_never_stops_the_masters_scopes(self):
        """Review 2, item 1: cleanup on the master's host stopped the master's EVE devices and left the wall off for good."""
        import twinax_agent, io, contextlib
        calls = []
        def undo(**k):
            calls.append(k)
            raise reserve.Busy(["twinax-1-9858adcd-3.scope"])
        fake = type("N", (), {"sweep": lambda self, keep: []})
        import outside, l6f_ovsnet

        class Gone:
            def __init__(self, run, path=None):
                pass

            def release_unused(self, everything=False):
                calls.append(("clouds", everything))
                return ["nc00000003"]

            def forget_stale(self):
                calls.append("stale")
                return ["nc00000005"]
        with patch.object(twinax_agent.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", "")), \
             patch.object(twinax_agent.host, "console_survival", lambda m: None), patch.object(twinax_agent.mptcp, "remove", lambda *a: None), \
             patch.object(twinax_agent.netmod, "Net", lambda *a: fake()), patch.object(twinax_agent.host, "untune", lambda p: []), \
             patch.object(twinax_agent, "_restore_load", lambda: {}), patch.object(reserve, "undo", undo), \
             patch.object(outside, "Clouds", Gone), patch.object(l6f_ovsnet, "sweep", lambda run, entries: calls.append(("ovs", entries)) or ["no00000007"]), \
             patch.object(outside, "bridged_accept", lambda run, remove=False: calls.append(("bridged", remove)) or 0), \
             patch.object(outside, "managers_leave", lambda run, remove=False: calls.append(("managers", remove)) or []), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(twinax_agent.main(["cleanup"]), 0)
        self.assertEqual(calls, [("bridged", True), {}, ("clouds", True), "stale", ("ovs", []), ("managers", True)])   # no mark, no stop of anything in the slice;
        self.assertIn("lab wall kept", out.getvalue())                         # every cloud and OVS bridge goes (E2-09)
        self.assertIn("clouds removed: nc00000003, nc00000005, no00000007", out.getvalue())

    def test_an_undone_wall_is_not_set_again_by_the_agent(self):
        import twinax_agent
        a = twinax_agent.Agent.__new__(twinax_agent.Agent)
        with patch.object(reserve, "apply", lambda: {"did": ["would log"], "wall": {"ok": False, "why": "x"}, "off": True}):
            with self.assertNoLogs("twinax-agent", level="INFO"):
                a.set_wall()


class MasterWall(unittest.TestCase):
    def test_the_master_applies_the_wall_again_every_ten_minutes_and_ticks_its_runtime_line(self):
        """Review 1, item 3: after the host agent's cleanup undid it, the master's wall came back only at a restart."""
        os.environ["TWINAX_CLUSTER_TEST"] = "1"
        import cluster
        ticks, applied = [], []
        with patch.object(reserve, "tick", lambda: ticks.append(1)), patch.object(cluster, "wall_apply", lambda: applied.append(1)):
            cluster._wall_forever(sleep=lambda s: None, rounds=int(cluster.WALL_APPLY_S / cluster.WALL_TICK_S) * 2)
        self.assertEqual((len(ticks), len(applied)), (600, 2))


if __name__ == "__main__":
    unittest.main()


class OwnUse(unittest.TestCase):
    """Owner 12-03 (workstation's card): a desktop's own programs held 4177 MB against a 1553 MB share, so no wall applied at
    all (member-hp read the same that day: 2909 MB against 2333). The reserve now follows the machine's own use."""
    setUp, apply, off = Apply.setUp, Apply.apply, Apply.off

    def own(self, mb):
        open(os.path.join(self.root, "memory.stat"), "w").write(f"anon {mb << 20}\nfile 0\nshmem 0\n")

    def test_the_reserve_is_the_share_or_the_machines_own_use_plus_half_the_share(self):
        self.assertEqual(reserve.reserve_mb(15530), 1553)
        self.assertEqual(reserve.reserve_mb(15530, 4177), 5120)            # workstation: 4177 + 776, in 256 MB steps
        self.assertEqual(reserve.reserve_mb(23337, 2909), 4096)            # member-hp 12-03: 2909 + 1166
        self.assertEqual(reserve.reserve_mb(31770, 1478), 3177)            # server-1 12-03: its share, as before
        self.assertEqual(reserve.plan(31770, 8, own=1478), reserve.plan(31770, 8))

    def test_a_little_change_of_own_use_keeps_the_wall_a_big_one_moves_it(self):
        self.assertEqual(reserve.keep_reserve(15530, 4300, 5120), 5120)    # a little more: the same wall
        self.assertEqual(reserve.keep_reserve(15530, 4000, 5120), 5120)    # a little less (under the 512 MB band): the same
        self.assertEqual(reserve.keep_reserve(15530, 3000, 5120), 3840)    # fallen by more than the band: smaller
        self.assertEqual(reserve.keep_reserve(15530, 4800, 5120), 5632)    # grown past it: larger
        self.assertEqual(reserve.keep_reserve(15530, 100, None), 1553)
        self.assertEqual(reserve.keep_reserve(23337, 300, 4096), 2333)     # review 12-03 #3: back to the share once it fits,
        self.assertEqual(reserve.keep_reserve(31770, 1478, 6144), 3177)    # also from under twice the share

    def test_own_use_enters_the_limits_once_and_a_busy_desktop_keeps_a_usable_lab(self):
        """Review 12-03 #2: RAM - 2R with R holding own use counted it twice (a 15.5 GB laptop with 7 GB own use got a
        256 MB slow-down line). Max = RAM - R - share/2, high = RAM - R - share, swap = share/2: at R = share as before."""
        for ram in (8 * GB, 15530, 32 * GB):
            self.assertEqual(reserve.plan(ram, 4, own=0), reserve.plan(ram, 4))
        share = reserve.reserve_mb(15530)
        for own in (4177, int(15530 * 0.45), int(15530 * 0.60)):
            p = reserve.plan(15530, 4, own=own)
            free_at_max = 15530 - own - p["max_mb"]
            self.assertGreaterEqual(free_at_max, share // 2, (own, p))     # the machine keeps half a share free at the wall
            self.assertGreater(p["high_mb"], 15530 - own - 2 * share, (own, p))
            self.assertEqual(p["swap_mb"], share // 2)
        self.assertEqual(reserve.plan(15530, 4, own=4177)["reserve_mb"], 5120)
        self.assertEqual(caps.probe()["reserve_mb"], reserve.reserve_mb(reserve.ram_mb()))   # placement: the share, never own use again

    def wall(self, ram, p, host, state):
        root = tree(tempfile.mkdtemp(), high=p["high_mb"], top=p["max_mb"], swap=p["swap_mb"], anon=0, used=0, host=host)
        read = lambda f: (f"MemTotal: {ram << 10} kB\nMemAvailable: {(ram - host) << 10} kB\n" if f == "/proc/meminfo"
                          else open(state).read() if f == state and os.path.exists(state) else reserve._read(f))
        return reserve.wall_state(ram, 4, root=root, read=read, dynamic=False, off=self.off, state=state)

    def test_apply_sizes_the_wall_from_own_use_keeps_it_and_the_check_agrees(self):
        ram, state = 15530, os.path.join(self.d, "state.json")
        self.own(4177)
        self.apply(ram, 4)
        p = json.load(open(state))["plan"]
        self.assertEqual((p["reserve_mb"], p["max_mb"], p["high_mb"]), (5120, ram - 5120 - 776, ram - 5120 - 1553))
        self.assertIn(f"MemoryMax={ram - 5120 - 776}M", open(os.path.join(self.units, f"{reserve.SLICE}.d", reserve.DROPIN)).read())
        self.cmds.clear()
        self.own(4300)                                                     # own use moves a little: nothing rewritten
        self.apply(ram, 4)
        self.assertNotIn(["systemctl", "daemon-reload"], self.cmds)
        self.assertEqual(json.load(open(state))["plan"]["reserve_mb"], 5120)
        w = self.wall(ram, p, 4177, state)
        self.assertTrue(w["ok"], w["why"])                                 # the wall applies on this desktop now
        old = reserve.plan(ram, 4)                                         # before 12-03: the share alone, no wall
        w = self.wall(ram, old, 4177, os.path.join(self.d, "none.json"))
        self.assertFalse(w["ok"])
        self.assertIn("own programs use more than its reserve", w["why"])

    def test_the_card_says_one_plain_sentence(self):
        why = "this machine's own programs use more than its reserve (4177 MB of 1553 MB): the lab devices could still grow"
        n = reserve.note({"ok": False, "why": why})
        self.assertEqual(n, "Labs on this machine have no memory limit right now: this machine's own programs are using the memory kept for them.")
        for why in ("this machine has no unified control group tree (cgroup v2): no memory wall for labs can be set",
                    "the memory wall for labs was turned off by hand (reserve undo); `reserve apply` sets it again",
                    "something new"):
            n = reserve.note({"ok": False, "why": why})
            self.assertTrue(n.startswith("Labs on this machine have no memory limit right now"), n)
            for internal in ("cgroup", "reserve", "MB", "`", ";"):
                self.assertNotIn(internal, n)


class OwnUseSafety(unittest.TestCase):
    setUp, apply, off = Apply.setUp, Apply.apply, Apply.off
    lab_mb, own_mb = 0, 0

    def figures(self):                         # the root group holds the machine's own use and the lab's
        s = os.path.join(self.root, reserve.SLICE)
        os.makedirs(s, exist_ok=True)
        open(os.path.join(s, "memory.stat"), "w").write(f"anon {self.lab_mb << 20}\nfile 0\nkernel 0\nshmem 0\n")
        open(os.path.join(self.root, "memory.stat"), "w").write(f"anon {(self.own_mb + self.lab_mb) << 20}\nfile 0\nshmem 0\n")

    def own(self, mb):
        self.own_mb = mb; self.figures()

    def lab_holds(self, mb):
        self.lab_mb = mb; self.figures()

    def test_the_hard_wall_is_never_lowered_under_what_a_running_lab_holds(self):
        """Review 12-03 #1: memory.max set under a group's use makes the kernel end a device while memory is not tight."""
        ram, state = 23337, os.path.join(self.d, "state.json")
        self.own(1000)
        self.apply(ram, 4)
        first = json.load(open(state))["plan"]
        self.assertEqual(first["reserve_mb"], reserve.reserve_mb(ram))
        self.lab_holds(first["max_mb"] - 300)                              # a big lab near its wall
        self.own(4000)                                                     # the machine's own use grows
        got = self.apply(ram, 4)
        self.assertEqual(json.load(open(state))["plan"]["max_mb"], first["max_mb"])
        self.assertTrue(any("kept as it is for now" in d for d in got["did"]), got["did"])
        self.lab_holds(1000)                                               # the lab shrank: the wall follows the machine now
        self.apply(ram, 4)
        self.assertEqual(json.load(open(state))["plan"]["reserve_mb"], reserve.reserve_mb(ram, 4000))

    def test_a_malformed_state_file_heals(self):
        state = os.path.join(self.d, "state.json")
        open(state, "w").write(json.dumps({"files": [], "plan": {"reserve_mb": "x", "ram_mb": 16 * GB, "cpus": 4}}))
        got = self.apply(16 * GB, 4)
        self.assertFalse(any("not set" in d for d in got["did"]), got["did"])
        self.assertIsInstance(json.load(open(state))["plan"]["reserve_mb"], int)
        self.assertEqual(reserve.applied_plan(16 * GB, 4, read=lambda f: '{"plan": {"reserve_mb": "x", "ram_mb": 16384, "cpus": 4}}'),
                         reserve.plan(16 * GB, 4))


class AuditL15(unittest.TestCase):
    def test_the_dynamic_line_never_writes_after_the_wall_was_turned_off_by_hand(self):
        """L15-8: tick() checked only the dynamic switch, not the off mark of an undo."""
        d = tempfile.mkdtemp()
        switch, off = os.path.join(d, "dyn"), os.path.join(d, "off")
        open(switch, "w").close(); open(off, "w").close()
        wrote = []
        self.assertIsNone(reserve.tick(root=d, read=lambda p: None, put=lambda p, v: wrote.append(v), switch=switch, off=off))
        self.assertEqual(wrote, [])

    def test_apply_and_undo_take_a_lock_beside_the_state(self):
        """L15-9: the master and its own agent applied at once and lost the values undo must put back."""
        d = tempfile.mkdtemp()
        state = os.path.join(d, "state.json")
        held = []
        orig = reserve._apply
        reserve._apply = lambda *a, **k: held.append(os.path.exists(state + ".lock"))
        try:
            reserve.apply(state=state)
        finally:
            reserve._apply = orig
        self.assertEqual(held, [True])

    def test_a_kill_line_the_journal_has_not_written_yet_is_read_again(self):
        """L15-10: the counters moved, the journal lagged, and the new counters were cached: the death read as "on its own"."""
        counters = ["1"]
        reads = [[], [(105.0, "Memory cgroup out of memory: oom-kill: task=qemu")]]
        look = reserve.OomLook(run=None, root="/x", read=lambda p: None, clock=lambda: 100.0)
        look.key = ("old",)
        orig_c, orig_k = reserve.oom_counters, reserve.kernel_lines
        reserve.oom_counters = lambda root, read: ("new",)
        reserve.kernel_lines = lambda since, run: reads.pop(0)
        try:
            self.assertEqual(look.lines_for(100.0), [])                      # not written yet
            self.assertEqual(look.lines_for(100.0), ["Memory cgroup out of memory: oom-kill: task=qemu"])   # read again
        finally:
            reserve.oom_counters, reserve.kernel_lines = orig_c, orig_k

    def test_the_periodic_apply_skips_a_round_while_an_undo_holds_the_lock(self):
        """Review 6 r4, item 6: an undo that stops devices holds the lock up to 120 s; the heartbeat's apply waited for it."""
        import fcntl
        d = tempfile.mkdtemp()
        state = os.path.join(d, "state.json")
        fd = os.open(state + ".lock", os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)                                  # held "by an undo"
        orig, ran = reserve._apply, []
        reserve._apply = lambda *a, **k: ran.append(1)
        try:
            t = time.monotonic()
            self.assertIsNone(reserve.apply(state=state))
            self.assertLess(time.monotonic() - t, 5)
            self.assertEqual(ran, [])
        finally:
            reserve._apply = orig
            os.close(fd)

    def test_a_counter_moved_by_another_programs_kill_is_taken_after_lag_s(self):
        """Review 6 r4, item 7: "lagging" had no bound: every later death read the journal."""
        look = reserve.OomLook(run=None, root="/x", read=lambda p: None, clock=lambda: 100.0)
        look.key = ("old",)
        orig_c, orig_k = reserve.oom_counters, reserve.kernel_lines
        reserve.oom_counters = lambda root, read: ("new",)
        reserve.kernel_lines = lambda since, run: []
        now = [0.0]
        look.mono = lambda: now[0]
        try:
            look.lines_for(100.0)
            now[0] = 5.0
            look.lines_for(100.0)
            self.assertEqual(look.key, ("old",))                         # still waiting for the journal
            now[0] = 11.0
            look.lines_for(100.0)
            self.assertEqual(look.key, ("new",))                         # taken after LAG_S
        finally:
            reserve.oom_counters, reserve.kernel_lines = orig_c, orig_k

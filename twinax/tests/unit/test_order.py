import contextlib
"""Ordered start (order.py): the order, the pace per machine, RAM as a hard line, what lets the next device go."""
import os, sys, threading, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import order


class Rank(unittest.TestCase):
    def test_priority_then_the_most_connected_then_the_id_when_nothing_is_measured(self):
        # a switch (7 links), two routers, a server, four hosts: the lab of proof V7
        prio = {1: 50, 2: 50, 3: 50, 4: 40, 5: 90, 6: 90, 7: 90, 8: 90}
        links = {1: 7, 2: 2, 3: 2, 4: 1, 5: 1, 6: 1, 7: 1, 8: 1}
        self.assertEqual(order.rank(prio, links), [4, 1, 2, 3, 5, 6, 7, 8])       # the server asked to be first; then the switch; hosts last
        self.assertEqual(order.rank({1: None, 2: None, 3: 10}, {2: 3}), [3, 2, 1])

    def test_the_slowest_to_get_ready_begins_first_and_an_unmeasured_one_counts_as_the_slowest(self):
        prio = {1: 50, 2: 50, 3: 50, 4: 50, 5: 80}
        expect = {1: 6.0, 2: 9.5, 3: None, 4: 6.0, 5: 0.2}
        links = {1: 1, 4: 3}
        self.assertEqual(order.rank(prio, links, expect=expect), [2, 3, 4, 1, 5])  # LPT inside a priority; links break a tie

    def test_devices_on_a_serial_link_start_together_at_the_later_place(self):
        prio = {1: 10, 2: 50, 3: 50, 4: 90}
        got = order.rank(prio, {}, serial=[(1, 4)])
        self.assertEqual(got, [2, 3, 1, 4])                                        # 1 waits for its serial peer, which starts last
        self.assertEqual(order.groups(got, [(1, 4)]), [[2], [3], [1, 4]])
        self.assertEqual(order.groups([1, 2, 3], [(9, 1)]), [[1], [2], [3]])       # a peer that is not being started: nothing to keep together


class Machine:
    """A machine the tests drive: its figures, its running set, a clock, and the launches made. A device it launches shows
    in its running set as booting (not ready, burning a CPU) until the test says otherwise."""
    def __init__(self, cpus=4, free=100000, reserve=1000, psi=50.0, worst=10.0):
        self.f = {"name": "m1", "cpus": cpus, "free_mb": free, "reserve_mb": reserve, "psi_cpu_now": psi, "worst_s": worst,
                  "wall": {"ok": True}}                                            # the memory wall in place (the Wall tests take it away)
        self.used, self.launched, self.refused, self.up, self.idle, self.t, self.tuning = {}, [], {}, {}, set(), 100.0, {}
        self.S = order.Starts(lambda m: dict(self.f), lambda m: {k: dict(v) for k, v in self.used.items() if v.get("machine", "m1") == m},
                              lambda: self.tuning, spawn=lambda fn: fn(), background=False, clock=lambda: self.t)

    def item(self, lab, node, machine="m1", units=1, need=0, pattern=True, key=None, wanted=None, quick=False, worst=10.0, show=True):
        def launch():
            self.launched.append((lab, node))
            ok = self.up.get((lab, node), True)
            if ok and show:
                self.used[(lab, node)] = {"cpu_s": 0.0, "mem_mb": 0, "nominal_mb": need, "ready": False, "pattern": pattern, "quick": quick,
                                          "worst_s": worst, "units": units, "machine": machine}
            return ok
        return order.Item(lab, node, machine, launch, wanted or (lambda: True), lambda why: self.refused.__setitem__((lab, node), why),
                          units=units, need_mb=need, pattern=pattern, key=key if key is not None else (50, 0, 0, node), quick=quick, worst_s=worst)

    def ready(self, lab, node):
        self.used[(lab, node)]["ready"] = True
        self.S.ready(lab, node)

    def step(self, dt=1.0):
        self.t += dt
        for k, e in self.used.items():
            if k not in self.idle:
                e["cpu_s"] = (e.get("cpu_s") or 0) + dt              # booting: one CPU
        return self.S.step()


class Pace(unittest.TestCase):
    def test_slots_are_the_cpus_less_the_machines_own_and_slide_as_devices_get_ready(self):
        M = Machine(cpus=4)
        M.S.run([M.item("L", n) for n in range(1, 7)], wait=False)
        self.assertEqual(M.step(), [("L", 1), ("L", 2), ("L", 3)])                 # 4 CPUs, one kept: three boot at once
        self.assertEqual(M.step(), [])                                             # busy, and the machine is not calm
        M.ready("L", 2)
        self.assertEqual(M.step(), [("L", 4)])                                     # one is ready: the next goes, not a whole wave
        M.ready("L", 1); M.ready("L", 3)
        self.assertEqual(M.step(), [("L", 5), ("L", 6)])

    def test_a_calm_machine_lets_one_more_go_per_look_though_its_slots_are_taken(self):
        M = Machine(cpus=2, psi=3.0)
        M.S.run([M.item("L", n) for n in range(1, 5)], wait=False)
        self.assertEqual(M.step(), [("L", 1), ("L", 2)])                           # one slot, then one more for the calm
        self.assertEqual(M.step(), [("L", 3)])
        M.f["psi_cpu_now"] = 60.0
        self.assertEqual(M.step(), [])

    def test_a_device_with_no_line_or_that_its_recorder_does_not_watch_counts_once_it_runs(self):
        """Review of 5c, item 2(b): `pattern` is what the recorder holds for the device, not the type file's word."""
        M = Machine(cpus=2)
        M.S.run([M.item("L", 100, pattern=False, key=(50, 0, 0, 0)), M.item("L", 1), M.item("L", 2)], wait=False)
        self.assertEqual(M.step(), [("L", 100)])
        self.assertEqual(M.step(), [("L", 1)])                                     # 100 runs with no line: its slot is free
        self.assertEqual(M.step(), [])
        M.used[("L", 1)]["pattern"] = False                                        # its type has a line, but the recorder refused it
        self.assertEqual(M.step(), [("L", 2)])

    def test_a_device_idle_two_looks_in_a_row_holds_no_slot_from_the_orders_own_samples(self):
        """Review of 5c, item 5: a reading over a window shorter than a clock tick must never free a slot."""
        M = Machine(cpus=2)
        M.S.run([M.item("L", 1), M.item("L", 2)], wait=False)
        self.assertEqual(M.step(), [("L", 1)])
        self.assertEqual(M.step(0.01), [])                                          # samples closer than 0.5 s are not taken
        M.idle.add(("L", 1))                                                       # it waits at a prompt (a line lost, a boot menu)
        self.assertEqual(M.step(), [])                                             # one idle look is not enough
        self.assertEqual(M.step(), [("L", 2)])

    def test_a_type_ready_in_under_a_second_holds_no_slot(self):
        M = Machine(cpus=2)
        M.S.run([M.item("L", 1, quick=True, worst=0.2), M.item("L", 2, quick=True, worst=0.2), M.item("L", 3), M.item("L", 4)], wait=False)
        self.assertEqual(M.step(), [("L", 1), ("L", 2), ("L", 3)])                 # one slot: the two quick ones never take it
        self.assertEqual(M.step(), [])

    def test_nothing_starting_there_means_the_next_always_goes_and_no_figures_never_hold_it(self):
        M = Machine()
        M.f = {"free_mb": 100000}                                                  # a machine that reports nothing else
        M.S.run([M.item("L", n, units=8, worst=None) for n in (1, 2)], wait=False)
        self.assertEqual(M.step(), [("L", 1)])                                     # bigger than every slot: alone, never stuck
        self.assertEqual(M.step(), [("L", 2)])                                     # never measured anywhere: no slot once it runs

    def test_a_failed_start_frees_its_slot(self):
        M = Machine(cpus=2)
        M.up[("L", 1)] = False
        M.S.run([M.item("L", 1), M.item("L", 2)], wait=False)
        self.assertEqual(M.step(), [("L", 1)])
        self.assertEqual(M.step(), [("L", 2)])

    def test_without_pressure_figures_load_per_cpu_decides(self):
        self.assertTrue(order.calm({}, "m", {"load1": 1, "cpus": 4}))
        self.assertFalse(order.calm({}, "m", {"load1": 6, "cpus": 4}))
        self.assertFalse(order.calm({}, "m", {}))
        self.assertTrue(order.calm({"m": {"psi_cpu": 30}}, "m", {"psi_cpu": 25.0}))          # the machine's own measured threshold
        self.assertTrue(order.calm({}, "m", {"psi_cpu_now": 2.0, "psi_cpu": 50.0}))         # pressure now beats the 10 s average
        self.assertEqual(order.slots({}, "m", {"cpus": 8, "reserve_cpus": 2}), 6)
        self.assertEqual(order.slots({"m": {"wave": 5}}, "m", {"cpus": 8}), 5)
        self.assertEqual(order.slots({}, "m", {}), order.DEFAULT_SLOTS)


class NeverStuck(unittest.TestCase):
    """Review of 5c, item 2: a slot that nothing frees must never hold a machine's queue for ever."""
    def test_a_hot_holder_that_never_says_ready_is_passed_after_twice_its_worst_measured_time(self):
        M = Machine(cpus=2, worst=10.0)
        M.S.run([M.item("L", 1, worst=10.0), M.item("L", 2)], wait=False)
        self.assertEqual(M.step(), [("L", 1)])
        with self.assertLogs("engine", level="WARNING") as said:
            got = [M.step() for _ in range(25)]
        self.assertEqual(sum(got, []), [("L", 2)])
        waited = next(i for i, g in enumerate(got) if g)
        self.assertGreaterEqual(waited, 19)                                        # not before 2 x 10 s
        self.assertIn("worst time to ready of node 1", said.output[0])

    def test_a_device_let_go_that_never_shows_on_its_machine_holds_nothing_after_two_looks(self):
        M = Machine(cpus=2)
        M.S.run([M.item("L", 1, show=False), M.item("L", 2)], wait=False)          # it left (a live move) or was never seen
        self.assertEqual(M.step(), [("L", 1)])
        self.assertEqual(M.step(), [])
        self.assertEqual(M.step(), [("L", 2)])

    def test_a_machine_that_does_not_answer_lets_its_waiting_starts_go_to_the_path_that_waits_for_it(self):
        M = Machine(cpus=2)
        M.S.run([M.item("L", 1), M.item("L", 2), M.item("L", 3)], wait=False)
        self.assertEqual(M.step(), [("L", 1)])
        M.f["usable"] = False
        self.assertEqual(M.step(), [("L", 2), ("L", 3)])
        self.assertEqual(M.S.pending(), {})

    def test_a_bad_pace_figure_costs_the_pace_never_the_ram_line(self):
        """Item 8, and review 2 finding 6: a hand-written order.json with a bad value never stops the queue, and never lets
        a device past the RAM line."""
        M = Machine(cpus=2, free=3000, reserve=500)
        M.tuning = {"m1": {"wave": "x"}}
        M.S.run([M.item("L", 1, need=1000), M.item("L", 2, need=5000), M.item("L", 3, need=1000)], wait=False)
        with self.assertLogs("engine", level="WARNING") as said:
            self.assertEqual(M.step(), [("L", 1), ("L", 3)])                       # four at a time; 2 is judged and refused
        self.assertIn(("L", 2), M.refused)
        self.assertIn("cannot be read", said.output[0])

    def test_a_machine_that_does_not_say_its_free_ram_admits_nothing_unjudged(self):
        M = Machine(cpus=4)
        del M.f["free_mb"]
        M.S.run([M.item("L", 1, need=1000)], wait=False)
        with self.assertLogs("engine", level="WARNING") as said:
            self.assertEqual(M.step(), [])
            self.assertEqual(M.step(), [])
        self.assertEqual(len(said.output), 1)                                      # one line, not one per look
        M.f["free_mb"] = 100000
        self.assertEqual(M.step(), [("L", 1)])

    def test_starts_on_a_machine_silent_about_its_free_ram_are_refused_with_why_after_a_bound(self):
        """Audit M-55: they waited for ever with only a log line; the device now says why, after NOFREE_S."""
        M = Machine(cpus=4)
        del M.f["free_mb"]
        M.S.run([M.item("L", 1, need=1000), M.item("L", 2, need=1000)], wait=False)
        with self.assertLogs("engine", level="WARNING"):
            self.assertEqual(M.step(), [])
            M.step(order.NOFREE_S - 2)
        self.assertEqual(M.refused, {})                                            # still within the bound
        M.step(2)
        self.assertEqual(M.launched, [])
        self.assertEqual(set(M.refused), {("L", 1), ("L", 2)})
        self.assertIn("has not said how much memory it has free", M.refused[("L", 1)])

    def test_a_silence_about_ram_starts_again_after_the_machine_was_unusable(self):
        """Review round 3, item 7: the silence counted from an earlier episode refused the starts at once on its return."""
        M = Machine(cpus=4)
        del M.f["free_mb"]
        M.S.run([M.item("L", 1, need=1000)], wait=False)
        with self.assertLogs("engine", level="WARNING"):
            M.step(order.NOFREE_S - 5)
            M.f["usable"] = False
            M.step()
        del M.f["usable"]
        M.S.run([M.item("L", 2, need=1000)], wait=False)
        M.step(10)
        self.assertNotIn(("L", 2), M.refused)                                      # a new silence: its own bound

    def test_a_holder_passed_over_once_holds_no_slot_for_the_next_ones(self):
        """Review 2, finding 3: one never-ready holder costs one wait, once."""
        M = Machine(cpus=2, worst=10.0)
        M.S.run([M.item("L", n, worst=10.0) for n in (1, 2, 3)], wait=False)
        self.assertEqual(M.step(), [("L", 1)])
        with self.assertLogs("engine", level="WARNING"):
            waits = [M.step() for _ in range(25)]
        self.assertEqual(sum(waits, []), [("L", 2)])                               # 2 passed 1 after one long wait
        M.ready("L", 2)
        self.assertEqual(M.step(), [("L", 3)])                                     # 3 does not wait on 1 again

    def test_absence_is_counted_once_per_look_however_many_heads_it_handles(self):
        """Review 2, finding 4: a device just up is not dropped in one look because two heads were judged in it."""
        M = Machine(cpus=2, free=3000, reserve=0)
        M.S.run([M.item("L", 1, show=False, need=100)], wait=False)
        self.assertEqual(M.step(), [("L", 1)])
        M.S.run([M.item("L", 2, need=9000), M.item("L", 3, need=100)], wait=False)
        self.assertEqual(M.step(), [])                                             # 2 refused, 3 waits: 1 still holds its slot
        self.assertIn(("L", 2), M.refused)
        self.assertEqual(M.step(), [("L", 3)])                                     # absent two looks: now it holds nothing


class Wall(unittest.TestCase):
    """The lead's decision on the RAM line of 5c (host-reserve brief): the over-commit stays only where the machine's
    memory wall for labs is in place; without it every running device owes its full nominal, ready or not."""
    def ready_one(self, M):
        M.used[("X", 9)] = {"cpu_s": 0, "mem_mb": 500, "nominal_mb": 2000, "ready": True, "pattern": True, "units": 1}

    def test_without_the_wall_a_ready_device_still_owes_what_it_has_not_touched_and_the_sentence_says_why(self):
        for wall in (None, {"ok": False, "why": "the memory wall for labs is not set up on this machine"}):
            M = Machine(cpus=16, free=2600, reserve=500)
            if wall is None:
                del M.f["wall"]                                                    # an agent from before the wall: it reports none
            else:
                M.f["wall"] = wall
            self.ready_one(M)
            M.S.run([M.item("L", 7, need=2000), M.item("L", 8, need=500)], wait=False)
            with self.assertLogs("engine", level="WARNING") as said:
                self.assertEqual(M.step(), [("L", 8)])                             # 2600 - 500 kept - 1500 untouched: 600 left
            self.assertIn("no memory wall for labs", M.refused[("L", 7)])
            self.assertIn("full RAM", said.output[0])

    def test_with_the_wall_the_same_ready_device_owes_nothing(self):
        M = Machine(cpus=16, free=2600, reserve=500)
        self.ready_one(M)
        M.S.run([M.item("L", 7, need=2000)], wait=False)
        self.assertEqual(M.step(), [("L", 7)])

    def test_one_device_outside_the_wall_makes_the_machine_count_all_at_full_ram(self):
        M = Machine(cpus=16, free=2600, reserve=500)
        self.ready_one(M)
        M.used[("E", 3)] = {"cpu_s": 0, "mem_mb": 100, "nominal_mb": 100, "ready": True, "pattern": False, "units": 1, "walled": False}
        M.S.run([M.item("L", 7, need=2000)], wait=False)
        with self.assertLogs("engine", level="WARNING"):
            self.assertEqual(M.step(), [])
        self.assertIn(("L", 7), M.refused)

    def test_never_more_than_the_wall_has_left(self):
        M = Machine(cpus=16, free=20000, reserve=500)
        M.f["wall"] = {"ok": True, "max_mb": 10000, "used_mb": 9000}
        M.S.run([M.item("L", 1, need=1500), M.item("L", 2, need=900)], wait=False)
        self.assertEqual(M.step(), [("L", 2)])                                     # free says 19.5 GB, the wall 1000 MB


class WallHold(unittest.TestCase):
    def test_a_machine_whose_wall_flips_gives_one_answer_for_a_minute(self):
        """Review 2, item 2: looks alternating in place and not admitted and refused the devices of one start in turn."""
        M = Machine(cpus=16, free=2600, reserve=500)
        M.used[("X", 9)] = {"cpu_s": 0, "mem_mb": 500, "nominal_mb": 2000, "ready": True, "pattern": True, "units": 1}
        got = []
        for i in range(6):
            M.f["wall"] = {"ok": i % 2 == 1, "why": "own programs"}
            M.S.run([M.item("L", 10 + i, need=1000)], wait=False)
            with self.assertLogs("engine", level="WARNING") if i == 0 else contextlib.nullcontext():
                got.append(bool(M.step()))
        self.assertEqual(got, [False] * 6)                                 # all judged without the wall: one answer
        M.t += 61
        M.f["wall"] = {"ok": True}
        M.S.run([M.item("L", 20, need=1000)], wait=False)
        self.assertEqual(M.step(), [("L", 20)])                            # a minute in place: the wall counts again


class Ram(unittest.TestCase):
    def test_what_does_not_fit_is_said_at_once_and_the_rest_still_starts(self):
        M = Machine(cpus=16, free=5000, reserve=1000)
        M.S.run([M.item("L", 1, need=2048), M.item("L", 2, need=2048), M.item("L", 3, need=64)], wait=False)
        self.assertEqual(M.step(), [("L", 1), ("L", 3)])
        self.assertIn("needs 2.0 GB", M.refused[("L", 2)])
        self.assertIn("1000 MB is kept for the machine itself", M.refused[("L", 2)])
        self.assertEqual(M.S.pending(), {})

    def test_what_running_devices_may_still_take_is_owed_whoever_started_them_and_counted_once(self):
        """Item 3: from the machine's running set (a start by another request, a service restart), nominal less used."""
        M = Machine(cpus=16, free=2600, reserve=500)
        M.used[("X", 9)] = {"cpu_s": 0, "mem_mb": 500, "nominal_mb": 2000, "ready": False, "pattern": True, "worst_s": 10, "units": 1}
        M.S.run([M.item("L", 2, need=700), M.item("L", 3, need=500)], wait=False)
        self.assertEqual(M.step(), [("L", 3)])                                     # 2600 - 500 kept - 1500 still owed: 600 left
        self.assertIn(("L", 2), M.refused)
        M.used.clear(); M.S.gone("L", 3); M.f["free_mb"] = 2600
        M.used[("X", 9)] = {"cpu_s": 0, "mem_mb": 500, "nominal_mb": 2000, "ready": True, "pattern": True, "units": 1}
        M.S.run([M.item("L", 7, need=2000)], wait=False)
        self.assertEqual(M.step(), [("L", 7)])                                     # ready: what it uses is in `free`, nothing owed
        M.used.clear(); M.f["free_mb"] = 2000
        M.used[("X", 8)] = {"cpu_s": 0, "mem_mb": None, "nominal_mb": 1000, "ready": False, "pattern": False, "units": 1}
        M.S.run([M.item("L", 4, need=600)], wait=False)
        self.assertEqual(M.step(), [])                                             # no reading yet: its nominal, once (2000-500-1000)
        self.assertIn(("L", 4), M.refused)

    def stop(self, M, k, machine="m1"):
        M.used.pop(k, None); M.S.stopped_on(k[0], k[1], machine); M.S.gone(*k)

    def test_a_device_stopped_and_started_again_is_not_refused_for_the_room_it_left(self):
        M = Machine(cpus=16, free=900, reserve=500)
        self.stop(M, ("L", 5))                                                     # it ran here, so its RAM is what the stop freed
        M.S.run([M.item("L", 5, need=1024)], wait=False)
        self.assertEqual(M.step(), [("L", 5)])                                     # 400 left, but it goes again, as a reload would
        self.stop(M, ("L", 5))
        M.S.run([M.item("L", 6, need=1024)], wait=False)
        self.assertEqual(M.step(), [])                                             # another device is judged as usual
        self.assertIn(("L", 6), M.refused)
        M.S.run([M.item("L", 5, need=1024)], wait=False)
        self.assertEqual(M.step(), [("L", 5)])
        M.S.gone("L", 5); M.used.pop(("L", 5), None)
        M.S.run([M.item("L", 5, need=1024)], wait=False)                           # started again already: used up
        self.assertEqual(M.step(), [])

    def test_a_device_that_never_ran_or_ran_elsewhere_is_judged(self):
        """Review 2, finding 2: Wipe all then Start all of a lab that never ran; a stop on m1 then a start on m2."""
        M = Machine(cpus=16, free=1200, reserve=500)
        M.S.gone("L", 7)                                                           # a stop of a device that did not run
        M.S.run([M.item("L", 7, need=1024)], wait=False)
        self.assertEqual(M.step(), [])
        self.assertIn(("L", 7), M.refused)
        M.S.stopped_on("L", 8, "m2")                                               # it ran on m2
        M.S.run([M.item("L", 8, need=1024)], wait=False)                           # and starts on m1
        self.assertEqual(M.step(), [])
        self.assertIn(("L", 8), M.refused)

    def test_an_exemption_ends_when_another_device_starts_on_that_machine(self):
        M = Machine(cpus=16, free=2000, reserve=500)
        self.stop(M, ("L", 5))
        M.S.run([M.item("L", 6, need=100)], wait=False)
        self.assertEqual(M.step(), [("L", 6)])                                     # the room it left may be 6's now
        M.f["free_mb"] = 1000
        M.S.run([M.item("L", 5, need=1024)], wait=False)
        self.assertEqual(M.step(), [])
        self.assertIn(("L", 5), M.refused)


class Queue(unittest.TestCase):
    def test_two_labs_share_the_machines_queue_by_rank_and_a_serial_pair_is_never_split(self):
        M = Machine(cpus=2)                                                        # one slot
        M.S.run([M.item("A", 1, key=(50, -9, 0, 1)), M.item("A", 2, key=(50, -6, 0, 2)), M.item("A", 3, key=(50, -6, 0, 3))],
                serial=[(2, 3)], wait=False)
        M.S.run([M.item("B", 1, key=(50, -8, 0, 1))], wait=False)
        self.assertEqual(M.step(), [("A", 1)])
        M.ready("A", 1)
        self.assertEqual(M.step(), [("B", 1)])                                     # the other lab's slower device comes before the pair
        M.ready("B", 1)
        self.assertEqual(M.step(), [("A", 2), ("A", 3)])                           # the pair goes whole, even past the slot

    def test_a_stop_anywhere_in_the_queue_lets_that_start_go_at_once(self):
        """Item 6: a stopped start behind a blocked head leaves the queue at the next look."""
        M = Machine(cpus=2)
        stopped = set()
        M.S.run([M.item("L", n, wanted=lambda n=n: n not in stopped) for n in (1, 2, 3, 4)], wait=False)
        self.assertEqual(M.step(), [("L", 1)])
        stopped.update({3, 4}); M.S.gone("L", 3); M.S.gone("L", 4)
        self.assertEqual(M.step(), [("L", 3), ("L", 4)])                           # their starts run now and find the stop
        self.assertEqual(M.S.pending(), {"m1": [("L", 2)]})

    def test_one_queue_per_machine(self):
        M = Machine(cpus=2)
        M.S.run([M.item("L", 1, machine="m1"), M.item("L", 2, machine="m1"), M.item("L", 3, machine="m2")], wait=False)
        self.assertEqual(sorted(M.step()), [("L", 1), ("L", 3)])

    def test_a_moves_start_goes_ahead_of_the_queue(self):
        """Item 9: a cold move's own wait must not run out behind a busy queue."""
        M = Machine(cpus=2)
        M.S.run([M.item("L", n) for n in (1, 2, 3)], wait=False)
        M.step()
        M.S.run([M.item("M", 7)], wait=False, first=True)
        M.ready("L", 1)
        self.assertEqual(M.step(), [("M", 7)])

    def test_run_returns_when_every_device_was_launched_or_refused_in_the_background(self):
        f = {"cpus": 2, "free_mb": 3000, "reserve_mb": 0, "psi_cpu_now": 90.0, "worst_s": 60.0}
        used = {}
        S = order.Starts(lambda m: f, lambda m: dict(used), tick=0.05)
        got = []
        def launch(n):
            got.append(n)
            used[("L", n)] = {"cpu_s": time.monotonic() * 1, "nominal_mb": 100, "ready": False, "pattern": True, "worst_s": 60.0}
            if n == 1:
                def done():
                    used[("L", 1)]["ready"] = True
                    S.ready("L", 1)
                threading.Timer(0.2, done).start()
            return True
        items = [order.Item("L", n, "m", lambda n=n: launch(n), need_mb=need) for n, need in ((1, 100), (2, 100), (3, 9000))]
        t0 = time.monotonic()
        run = S.run(items, wait=False)
        self.assertTrue(run.done.wait(3))
        self.assertEqual(got, [1, 2])                                              # 2 waited for 1's readiness; 3 did not fit
        self.assertGreaterEqual(time.monotonic() - t0, 0.15)

    def test_withdraw_takes_back_what_still_waits(self):
        M = Machine(cpus=2)
        items = [M.item("L", n) for n in (1, 2, 3)]
        M.S.run(items, wait=False)
        M.step()
        self.assertEqual(sorted(it.node for it in M.S.withdraw(items)), [2, 3])
        self.assertEqual(M.S.pending(), {})


class Tuning(unittest.TestCase):
    def test_the_fastest_sweep_is_kept(self):
        t = {}
        self.assertEqual(order.wave_size(t, "m1", cpus_fast=6), 6)
        order.tune(t, "m1", [{"wave": 2, "psi_cpu": 4.0, "all_ready_s": 40.0}, {"wave": 4, "psi_cpu": 6.5, "all_ready_s": 31.0}, {"wave": 8, "psi_cpu": 9.0, "all_ready_s": None}])
        self.assertEqual((order.slots(t, "m1", {"cpus": 16}), t["m1"]["psi_cpu"]), (4, 6.5))
        self.assertIsNone(order.tune({}, "m2", []))


if __name__ == "__main__":
    unittest.main()

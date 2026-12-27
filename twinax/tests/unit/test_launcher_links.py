"""Engine step 6 on an agent: the tap named per lab (and a running device kept on the old name until its next start), the
link values of each port applied when it is wired, a QEMU told its cable is pulled (QMP set_link), and the report that
says what is true here (link fingerprints, the kernel's counters)."""
import copy, json, os, sys, threading, time, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
from test_launcher import Base, FakeLink, LAB, VNI, agent_dir, vios, vpcs     # the same fake machine as the launcher's tests
import launcher, linkend, twinax_agent, net

LAB2 = "11111111-4628-4df5-a179-9106e3c27500"
NEW0, NEW1, OLD0, OLD1 = "nt9858adcd0200", "nt9858adcd0201", "nt2_0", "nt2_1"


def with_link(e, iface=0, **want):
    e = copy.deepcopy(e)
    for p in e["ports"]:
        if p["iface"] == iface:
            p["link"] = {"stopped": False, "down": False, "conditioning": None, **want}
    return e


class FakeQmp:
    sent, fail = [], False

    def __init__(self, path, timeout=10.0):
        if FakeQmp.fail:
            raise OSError("QMP busy")
        self.path = path

    def cmd(self, name, args=None, timeout=10.0):
        FakeQmp.sent.append((name, args))
        return {}

    def close(self):
        pass


class TapNames(Base):
    def adopt_old_device(self):
        """A device an agent from before step 6 started: its unit runs, its taps have the old names."""
        self.host.units["twinax-9858adcd-2"] = {"cmd": [], "argv": []}
        self.host.links |= {OLD0, OLD1, f"nb{VNI}"}

    def test_a_running_device_keeps_its_old_taps_without_a_gap_until_its_next_start(self):
        self.adopt_old_device()
        L = self.launcher()
        L._held_by_unit = lambda k, e, names: set(names) & {OLD0, OLD1}             # its QEMU has them open
        L.reconcile([vios()])
        self.assertEqual(self.host.count("systemd-run"), 0)                         # adopted, never started again
        self.assertIn(["ip", "link", "set", "dev", OLD0, "master", f"nb{VNI}"], self.host.cmds)   # wired on the taps QEMU holds
        self.assertFalse(any(NEW0 in c for c in self.host.cmds))                    # no tap of the new name made under it
        self.assertFalse(any(c[:3] == ["ip", "link", "del"] and c[4] in (OLD0, OLD1) for c in self.host.cmds))   # never swept
        self.assertTrue({OLD0, OLD1} <= self.host.links)
        L.reconcile([vios()])
        self.assertTrue({OLD0, OLD1} <= self.host.links)
        # its next start (a stop, then a start): the taps of its lab's name, and the old ones go
        L.reconcile([])
        self.assertNotIn(OLD0, self.host.links)
        L.reconcile([vios()])
        argv = self.host.units["twinax-9858adcd-2"]["argv"]
        self.assertTrue(any(f"ifname={NEW0}," in a for a in argv), argv)
        self.assertIn(NEW0, self.host.links)

    def test_a_device_this_agent_started_is_never_taken_for_an_old_one(self):
        L = self.launcher()
        L.reconcile([vios()])
        again = self.launcher()                                                     # the agent restarted
        self.host.links.add(OLD0)                                                   # a stale old tap of some other lab's node 2
        again.reconcile([vios()])
        self.assertFalse(again.legacy.get((LAB, 2)))
        self.assertNotIn(OLD0, self.host.links)                                     # no device holds it: swept

    def test_a_same_number_old_tap_its_unit_does_not_hold_is_never_taken(self):
        """Review 1 of part 6, item 1: lab A's node 2 runs on nt2_0 from before step 6; lab B's node 2 is adopted (or seen
        during its own gated start): it must not take A's tap."""
        self.adopt_old_device()
        L = self.launcher()
        L._held_by_unit = lambda k, e, names: set()                                # B's unit holds nothing of that name
        L.reconcile([vios()])
        self.assertFalse(L.legacy[(LAB, 2)])
        self.assertNotIn(["ip", "link", "set", "dev", OLD0, "master", f"nb{VNI}"], self.host.cmds)

    def test_a_pass_during_a_gated_start_never_decides_old_taps(self):
        """Review 1, item 1: with the gated start the unit is alive before its taps exist and before `launched` is set;
        a pass in that window took any same-number old tap. Never decided while the start job runs."""
        L = self.launcher()
        self.host.units["twinax-9858adcd-2"] = {"cmd": [], "argv": []}             # the unit is up, waiting for its word
        self.host.links |= {OLD0, f"nb{VNI}"}                                     # another lab's node 2, from before step 6
        L.states[(LAB, 2)] = {"state": "starting", "reason": ""}                  # not launched yet
        L.jobs[(LAB, 2)] = type("Job", (), {"is_alive": lambda self: True})()
        L._held_by_unit = lambda k, e, names: set(names)                          # even if it looked held, nothing is decided now
        L.reconcile([vios()])
        self.assertNotIn((LAB, 2), L.legacy)
        self.assertFalse(any(OLD0 in c and "master" in c for c in self.host.cmds))
        self.assertIn(OLD0, self.host.links)                                      # and never swept under its owner

    def tree(self, procs_in_cgroup=True):
        """A stand-in for the kernel's tables: the unit's cgroup folder and /proc with one QEMU holding nt2_0."""
        import tempfile
        root = tempfile.mkdtemp()
        unit = os.path.join(root, "cg", "twinax-9858adcd-2.service")
        os.makedirs(os.path.join(unit, "sub"))
        os.makedirs(os.path.join(root, "proc", "4242", "fdinfo"))
        os.makedirs(os.path.join(root, "proc", "77", "fdinfo"))
        with open(os.path.join(unit, "sub", "cgroup.procs"), "w") as f:
            f.write("4242\n" if procs_in_cgroup else "")
        with open(os.path.join(root, "proc", "4242", "fdinfo", "9"), "w") as f:
            f.write("pos:\t0\nflags:\t02\niff:\tnt2_0\n")
        with open(os.path.join(root, "proc", "4242", "fdinfo", "3"), "w") as f:
            f.write("pos:\t0\n")
        with open(os.path.join(root, "proc", "4242", "cgroup"), "w") as f:
            f.write("0::/system.slice/twinax-9858adcd-2.service/sub\n")
        with open(os.path.join(root, "proc", "77", "cgroup"), "w") as f:
            f.write("0::/system.slice/twinax-agent.service\n")
        with open(os.path.join(root, "proc", "77", "fdinfo", "4"), "w") as f:
            f.write("iff:\tnt2_1\n")                                         # another process's tap: not this unit's
        return root

    def test_the_kernels_tables_are_read_for_who_holds_a_tap(self):
        """Review 2, finding 3: the real reader, on a stand-in cgroup and /proc tree (every other test replaced it)."""
        L = self.launcher()
        root = self.tree()
        L.cgroup, L.proc_root = os.path.join(root, "cg"), os.path.join(root, "proc")
        self.assertEqual(L._held_by_unit((LAB, 2), vios(), {"nt2_0", "nt2_1"}), {"nt2_0"})
        root = self.tree(procs_in_cgroup=False)                                   # the folder gives no pid: /proc/<pid>/cgroup does
        L.cgroup, L.proc_root = os.path.join(root, "cg"), os.path.join(root, "proc")
        self.assertEqual(L._held_by_unit((LAB, 2), vios(), {"nt2_0"}), {"nt2_0"})
        L.cgroup, L.proc_root = os.path.join(root, "nothing"), os.path.join(root, "nothing")
        self.assertIsNone(L._held_by_unit((LAB, 2), vios(), {"nt2_0"}))           # cannot tell: never a "no"

    def test_a_unit_in_the_lab_slice_is_read_from_its_own_folder(self):
        """Stack merge: with the host reserve a device unit runs in twinaxlab.slice, beside system.slice; its folder there
        gives its pids (no /proc/<pid>/cgroup needed)."""
        import shutil
        L = self.launcher()
        root = self.tree()
        os.makedirs(os.path.join(root, "system.slice"))
        shutil.move(os.path.join(root, "cg"), os.path.join(root, "twinaxlab.slice"))
        os.remove(os.path.join(root, "proc", "4242", "cgroup"))
        L.cgroup, L.proc_root = os.path.join(root, "system.slice"), os.path.join(root, "proc")
        self.assertEqual(L._held_by_unit((LAB, 2), vios(), {"nt2_0", "nt2_1"}), {"nt2_0"})

    def test_an_alive_unit_whose_processes_cannot_be_read_is_neither_decided_nor_wired(self):
        self.adopt_old_device()
        L = self.launcher()
        L._held_by_unit = lambda k, e, names: None
        L.reconcile([vios()])
        self.assertNotIn((LAB, 2), L.legacy)
        self.assertFalse(any(OLD0 in c and "master" in c for c in self.host.cmds))
        self.assertFalse(any(c[:3] == ["ip", "link", "del"] and c[4] in (OLD0, OLD1) for c in self.host.cmds))

    def test_the_sweep_never_removes_an_old_tap_a_process_holds(self):
        n = net.Net(self.host.run)
        self.host.links |= {OLD0, "nt9858adcd0300"}
        n.carrier = lambda dev: 1
        gone = n.sweep(set())
        self.assertNotIn(OLD0, gone)
        self.assertIn("nt9858adcd0300", gone)                                     # a new name is the launcher's to keep or not

    def test_two_labs_with_the_same_node_number_on_one_agent_get_their_own_taps(self):
        L = self.launcher()
        other = vios(lab=LAB2, console_port=32999)
        other["ports"][0]["net_vni"] = VNI + 1
        L.reconcile([vios(), other])
        self.assertIn(["ip", "link", "set", "dev", NEW0, "master", f"nb{VNI}"], self.host.cmds)
        self.assertIn(["ip", "link", "set", "dev", "nt111111110200", "master", f"nb{VNI + 1}"], self.host.cmds)
        self.assertNotIn(["ip", "link", "set", "dev", NEW0, "master", f"nb{VNI + 1}"], self.host.cmds)


class PortLinks(Base):
    def setUp(self):
        super().setUp()
        FakeQmp.sent, FakeQmp.fail = [], False
        for p in (patch.object(launcher.syncmod, "Qmp", FakeQmp), patch.object(linkend, "verify", lambda dev, want, run: True)):
            p.start()
            self.addCleanup(p.stop)
        real, drops = self.host.run, set()                                          # the stop's drops, as tc lists them

        def run(cmd):
            c = list(cmd)
            if c[:3] == ["tc", "filter", "add"] and "matchall" in c:
                drops.add((c[4], c[5]))
            elif c[:3] == ["tc", "filter", "del"]:
                drops.discard((c[4], c[5]))
            elif c[:3] == ["tc", "qdisc", "del"] and c[-1] == "clsact":
                drops.difference_update({d for d in drops if d[0] == c[4]})
            elif c[:4] == ["tc", "-j", "filter", "show"]:
                real(cmd)
                return 0, json.dumps([{"pref": 1, "kind": "matchall"}, {"pref": 1, "kind": "matchall", "options": {"handle": 1}}]) if (c[5], c[6]) in drops else "[]"
            return real(cmd)
        self.host.run = run

    def tc(self, dev):
        return [c for c in self.host.cmds if c[:1] == ["tc"] and dev in c]

    def test_a_stopped_conditioned_port_is_applied_at_the_start_and_changed_live_without_a_restart(self):
        L = self.launcher()
        cond = linkend.check({"delay_ms": 30})
        L.reconcile([with_link(vios(), stopped=True, conditioning=cond)])
        self.assertIn(["tc", "qdisc", "replace", "dev", NEW0, "root", "netem", "limit", "3000", "delay", "30ms", "corrupt", "0%", "rate", "0bit"], self.host.cmds)
        self.assertIn(["tc", "filter", "add", "dev", NEW0, "ingress", "pref", "1", "handle", "1", "matchall", "action", "drop"], self.host.cmds)
        self.assertEqual(self.tc(NEW1), [])                                         # a port with no link values is left alone
        self.host.cmds.clear()
        L.reconcile([with_link(vios(), stopped=False, conditioning=cond)])          # start the link: the device runs on
        self.assertIn(["tc", "qdisc", "del", "dev", NEW0, "clsact"], self.host.cmds)  # only the stop was there: one delete
        self.assertEqual((self.host.count("systemd-run"), self.host.stopped), (0, []))
        self.host.cmds.clear()
        L.reconcile([with_link(vios(), stopped=False, conditioning=cond)])          # nothing changed: nothing sent
        self.assertEqual(self.tc(NEW0), [])

    def test_a_port_whose_link_values_went_away_is_cleared_even_after_an_agent_restart(self):
        """Review 1, item 3: a cut cable's record is gone on the master; the port's `link` disappears from the spec."""
        L = self.launcher()
        L.reconcile([with_link(vios(), stopped=True, conditioning=linkend.check({"delay_ms": 30}))])
        again = self.launcher()                                                     # restarted: it reads what it applied
        self.host.cmds.clear()
        again.reconcile([vios()])                                                   # no `link` on the port any more
        self.assertIn(["tc", "qdisc", "del", "dev", NEW0, "clsact"], self.host.cmds)
        self.assertIn(["tc", "qdisc", "del", "dev", NEW0, "root", "netem"], self.host.cmds)
        self.host.cmds.clear()
        again.reconcile([vios()])
        self.assertFalse(any(c[:1] == ["tc"] and NEW0 in c for c in self.host.cmds))      # once

    def test_disconnect_is_told_to_the_qemu_once_and_again_after_an_agent_restart(self):
        L = self.launcher()
        L.reconcile([with_link(vios())])
        L.reconcile([with_link(vios(), down=True)])
        self.assertEqual(FakeQmp.sent, [("set_link", {"name": "nt0", "up": False})])
        L.reconcile([with_link(vios(), down=True)])
        self.assertEqual(len(FakeQmp.sent), 1)                                      # once per change
        again = self.launcher()                                                     # restarted: what QEMU holds is not known
        again.reconcile([with_link(vios(), down=True)])
        self.assertEqual(FakeQmp.sent[-1], ("set_link", {"name": "nt0", "up": False}))
        again.reconcile([with_link(vios(), down=False)])
        self.assertEqual(FakeQmp.sent[-1], ("set_link", {"name": "nt0", "up": True}))

    def test_a_cut_cable_puts_a_pulled_qemu_port_back_once(self):
        """Review 2 of part 6, finding 1: the port had no `link` any more, so `set_link up` was never sent."""
        L = self.launcher()
        L.reconcile([with_link(vios())])
        L.reconcile([with_link(vios(), down=True)])                                 # disconnected
        FakeQmp.sent.clear()
        L.reconcile([vios()])                                                       # the cable is cut: no link on the port
        L.reconcile([vios()])
        self.assertEqual(FakeQmp.sent, [("set_link", {"name": "nt0", "up": True})])

    def test_a_cut_cable_puts_a_pulled_qemu_port_back_after_an_agent_restart(self):
        L = self.launcher()
        L.reconcile([with_link(vios())])
        L.reconcile([with_link(vios(), down=True)])
        again = self.launcher()                                                     # restarted between the disconnect and the cut
        FakeQmp.sent.clear()
        again.reconcile([vios()])
        again.reconcile([vios()])
        self.assertEqual(FakeQmp.sent, [("set_link", {"name": "nt0", "up": True})])
        third = self.launcher()                                                     # and once only: nothing is left to put back
        third.reconcile([vios()])
        self.assertEqual(len(FakeQmp.sent), 1)

    def test_a_busy_qemu_is_asked_to_put_the_port_back_at_the_next_pass(self):
        L = self.launcher()
        L.reconcile([with_link(vios())])
        L.reconcile([with_link(vios(), down=True)])
        FakeQmp.sent.clear()
        FakeQmp.fail = True
        L.reconcile([vios()])
        FakeQmp.fail = False
        L.reconcile([vios()])
        self.assertEqual(FakeQmp.sent, [("set_link", {"name": "nt0", "up": True})])

    def test_a_qemu_that_does_not_answer_is_asked_again_and_the_link_stays_pending(self):
        L = self.launcher()
        L.reconcile([with_link(vios())])
        FakeQmp.fail = True
        L.reconcile([with_link(vios(), down=True)])
        e = L.entry((LAB, 2), with_link(vios(), down=True))
        self.assertNotIn(0, L.link_sigs((LAB, 2), e))                               # not reported as done
        FakeQmp.fail = False
        L.reconcile([with_link(vios(), down=True)])
        self.assertEqual(L.link_sigs((LAB, 2), e)[0], linkend.sig(e["ports"][0]["link"]))

    def test_a_containers_pulled_cable_is_its_veth_down_and_never_brought_up_on_the_way(self):
        n = net.Net(self.host.run)
        self.host.links.add(NEW0)
        self.assertTrue(n.ensure_veth(NEW0, f"nb{VNI}", "twinax-9858adcd-2", "eth0", None, {NEW0}, up=False))
        mine = [c for c in self.host.cmds if c[:4] == ["ip", "link", "set", "dev"] and c[4] == NEW0]
        self.assertIn(["ip", "link", "set", "dev", NEW0, "down"], mine)
        self.assertNotIn(["ip", "link", "set", "dev", NEW0, "up"], mine)

    def test_the_report_says_what_is_applied_and_the_kernels_counters(self):
        L = self.launcher()
        L.net_dev = lambda: ("h1\nh2\n" f"{NEW0}: 500 5 0 1 0 0 0 0 700 7 0 2 0 0 0 0\n" f"{NEW1}: 9 9 0 0 0 0 0 0 9 9 0 0 0 0 0 0\n")
        e = with_link(vios(), stopped=True)
        L.reconcile([e])
        [r] = L.report()
        self.assertEqual(r["links"], {"0": linkend.sig(e["ports"][0]["link"])})
        self.assertEqual(r["counters"], {"0": {"tx": {"bytes": 500, "packets": 5, "drops": 1}, "rx": {"bytes": 700, "packets": 7, "drops": 2}}})
        # the uncabled port has no counters to show; a device with no link values reports none

    def test_a_live_devices_report_carries_its_folders_disk_use_read_once_a_minute(self):
        """Audit 12-13, C1-12: the Status page's Disk column had no number for any device."""
        L = self.launcher()
        L.net_dev = lambda: ""
        e = with_link(vios(), stopped=True)
        L.reconcile([e])
        k = next(iter(L.states))
        L.states[k]["state"] = "running"
        d = L.workdir(*k)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "disk.qcow2"), "wb") as f:
            f.write(b"x" * (3 << 20))
        [r] = L.report()
        self.assertEqual(r["disk_mb"], 3)
        with open(os.path.join(d, "more"), "wb") as f:
            f.write(b"x" * (2 << 20))
        self.assertEqual(L.report()[0]["disk_mb"], 3)                       # cached for a minute
        L.disk_seen[k] = (L.disk_seen[k][0] - 61, 3)
        self.assertEqual(L.report()[0]["disk_mb"], 5)

    def test_a_device_on_a_cloud_that_waits_carries_why_in_its_report(self):
        import outside
        L = self.launcher()
        e = with_link(vios(), stopped=True)
        L.reconcile([e])
        L.entry = lambda k, x: {**x, "ports": [{**x["ports"][0], "outside": "tap:host0"}]}
        b = outside.names("tap:host0")["bridge"]
        with unittest.mock.patch.object(outside, "waits", lambda state_dir=None: {b: "its cloud waits: another program holds the host tap host0"}):
            [r] = L.report()
        self.assertIn("host tap host0", r["cloud_wait"])
        with unittest.mock.patch.object(outside, "waits", lambda state_dir=None: {}):
            [r] = L.report()
        self.assertNotIn("cloud_wait", r)

    def test_a_port_that_could_not_be_connected_is_said_from_the_second_try_on(self):
        """Duet A-703: the device showed "running" with a dead port, and only its machine's journal knew why."""
        L = self.launcher()
        e = with_link(vios(), stopped=True)
        L.reconcile([e])
        k = (e["lab"], int(e["node"]))
        L.wired.pop(k, None)
        with unittest.mock.patch.object(L.net, "wire", lambda *a: ["outside nat"]):
            L._wire(k, e)
            self.assertNotIn("cloud_wait", L.report()[0])                    # a moment, not news
            L.wire_retry[k]["at"] = 0
            L._wire(k, e)
            self.assertIn('its cloud "nat" could not be made', L.report()[0]["cloud_wait"])
            L.wire_retry[k]["at"] = 0
        with unittest.mock.patch.object(L.net, "wire", lambda *a: []):
            L._wire(k, e)
        self.assertNotIn("cloud_wait", L.report()[0])

    def test_several_devices_with_link_values_still_stop_together_and_never_hang(self):
        """Rules page, lesson 1: every agent change gets the multi-device stop with a last copy that takes the lock."""
        L = self.launcher()
        devs = [with_link({**vpcs(), "node": n, "console_port": 33000 + n}, stopped=True) for n in range(1, 9)]
        L.reconcile(devs)
        order = []
        L.before_stop = lambda lab8, node, budget=None: (L.lock.acquire(), order.append(node), L.lock.release())
        done = threading.Event()
        threading.Thread(target=lambda: (L.reconcile([]), done.set()), daemon=True).start()
        self.assertTrue(done.wait(5), "the agent hung stopping several devices")
        self.assertEqual(sorted(order), list(range(1, 9)))


class ReadBack(Base):
    def test_a_port_is_reported_applied_only_when_the_kernel_shows_it(self):
        """Review 1, item 13: the report said "applied" from memory, never from the kernel."""
        L = self.launcher()
        with patch.object(linkend, "verify", lambda dev, want, run: False):
            L.reconcile([with_link(vios(), stopped=True)])
            self.assertEqual(L.link_sigs((LAB, 2), L.entry((LAB, 2), with_link(vios(), stopped=True))), {})
        r = lambda answers: (lambda cmd: next((v for k, v in answers.items() if " ".join(cmd).startswith(k)), (0, "[]")))
        drop = '[{"pref":1,"kind":"matchall","options":{"handle":1}}]'
        both = {"tc -j filter show dev t ingress": (0, drop), "tc -j filter show dev t egress": (0, drop)}
        self.assertTrue(linkend.verify("t", {"stopped": True}, r(both)))
        self.assertFalse(linkend.verify("t", {"stopped": True}, r({})))
        # fixes10b review of part 6, item 4: only the ingress hook was read; in a tcx cable it is the egress drop that
        # holds frames toward this end, so a stop with its ingress drop alone is not applied
        self.assertFalse(linkend.verify("t", {"stopped": True}, r({"tc -j filter show dev t ingress": (0, drop)})))
        self.assertFalse(linkend.verify("t", {"stopped": True}, r({"tc -j filter show dev t egress": (0, drop)})))
        self.assertFalse(linkend.verify("t", {"stopped": False}, r({"tc -j filter show dev t egress": (0, drop)})))   # a drop left: not started
        self.assertTrue(linkend.verify("t", {"stopped": False}, r({})))
        self.assertFalse(linkend.verify("t", {"conditioning": linkend.check({"delay_ms": 5})}, r({})))
        self.assertTrue(linkend.verify("t", {"conditioning": linkend.check({"delay_ms": 5})}, r({"tc -j qdisc show": (0, '[{"kind":"netem"}]')})))


class Report(Base):
    def test_counters_moving_alone_never_make_a_report(self):
        link = FakeLink({"v": 5, "devices": [with_link(vios())], "wipe": [], "probe": []})
        L = self.launcher()
        ticks = [0]
        L.net_dev = lambda: f"h1\nh2\n{NEW0}: {ticks[0]} 1 0 0 0 0 0 0 1 1 0 0 0 0 0 0\n"
        a = twinax_agent.Agent(agent_dir(), link=link, sleep=lambda s: None, probe=lambda: {}, resources=lambda: {}, launcher=L,
                             sh=self.host.run, clock=lambda: 1000.0)
        a.want_v = 5
        a.sync()
        a.sync()
        n = len(link.posts)
        ticks[0] = 99999                                                            # traffic moved the counters
        a.sync()
        self.assertEqual(len(link.posts), n)


if __name__ == "__main__":
    unittest.main()

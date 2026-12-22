"""Warm move + carry of unsaved config (brief helper-cluster5b): the sequence against fake agents and a fake IOS console, and the
config normalisation per device type."""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import test_mover as tm
import carry, mover, reapply

SAVED = "hostname R1\ninterface Gi0/0\n ip address 10.0.0.1 255.255.255.0\n"


def set_console(send=None, **kw):
    if send in ("show configuration | display set", "show configuration commands"):
        return f"{send}\nset system host-name router\nrouter>"
    return "router>"


class FakeIOS:
    """A console that behaves like a small IOS: running/startup config, config mode, optional login, optional slow boot."""
    def __init__(self, running=SAVED, saved=SAVED, boot_polls=0, login=False, ignore_config=False, drift=None, user_mode=False, enable_pw=None):
        self.run, self.saved = [l for l in running.split("\n") if l], saved
        self.polls, self.boot_polls, self.login, self.ignore, self.drift = 0, boot_polls, login, ignore_config, drift
        self.conf, self.typed, self.reads, self.authed = False, [], 0, not login
        self.user, self.enable_pw, self.asked = user_mode, enable_pw, False   # user_mode: `R1>` until `enable`, as after a fresh boot

    def prompt(self):
        return "R1(config)#" if self.conf else "R1>" if self.user else "R1#"

    mute, muted = 0, 0                                                      # silent reads right after `end` (IOS applying a paste)
    noise = ""                                                              # printed at every new console session (IOS exec banner)

    def io(self, send=None, wait=3.0, wake=None):
        return self.noise + self._io(send, wait, wake) if self.authed and not self.conf else self._io(send, wait, wake)

    def _io(self, send=None, wait=3.0, wake=None):
        if self.muted:
            self.muted -= 1
            return ""
        if send is None:
            self.polls += 1
            if self.polls <= self.boot_polls:
                return "Booting...\n"
            return self.prompt() if self.authed else "\nUsername:"
        if not self.authed:
            if send == "admin":
                return "\nPassword:"
            if send == "secret":
                self.authed = True
                return "\nR1#"
            return "\nUsername:"
        self.typed.append(send)
        if self.user:
            if self.asked:
                self.asked = False
                if send == self.enable_pw:
                    self.user = False
                return "\n" + self.prompt()
            if send == "enable":
                if self.enable_pw:
                    self.asked = True
                    return "enable\nPassword: "
                self.user = False
                return "enable\n" + self.prompt()
            return f"{send}\n% Invalid input detected at '^' marker.\n{self.prompt()}"
        if self.conf:
            if send in ("end", "\x1a"):                                     # Ctrl-Z ends config mode like `end`
                self.conf = False
                self.muted = self.mute
            elif not self.ignore and send not in self.run:                  # a real IOS takes a repeated line as a no-op
                self.run.append(send)
            return f"{send}\n{self.prompt()}"
        if send == "configure terminal":
            self.conf = True
        elif send == "show running-config":
            self.reads += 1
            if self.drift and self.reads >= self.drift[0]:
                self.run = [l for l in self.run if l != self.drift[1]] + [self.drift[1] + str(self.reads) if self.drift[2] else self.drift[1]]
            return f"{send}\nBuilding configuration...\nCurrent configuration : 99 bytes\n" + "\n".join(self.run) + "\nend\n" + self.prompt()
        elif send == "show startup-config":
            return f"{send}\n" + self.saved + "\n" + self.prompt()             # IOS echoes the command first
        return f"{send}\n{self.prompt()}"


class WAgent(tm.MigAgent):
    """A member whose report also carries `dirty` (bytes written since the last disk copy began)."""
    dirty = 0
    answers = True                    # agent 0.7.19 answers the move's ask with a count read then (audit M-07)

    def __call__(self, secs):
        super().__call__(secs)
        asks = {(e["lab"], int(e["node"])): e.get("sync_now") for e in self.ctl.desired.get(self.mid)["devices"]}
        for r in self.ctl.reports[self.mid]["running"]:
            r["dirty"] = self.dirty
            if self.answers and asks.get((r["lab"], int(r["node"]))):      # agent 0.7.19: the count read when asked, with the ask
                r["dirty_for"] = asks[(r["lab"], int(r["node"]))]


class WOps(tm.Ops):
    def __init__(self, ctl, consoles, kind="ios", cred=None, **kw):
        super().__init__(ctl, "sat1", **kw)
        self.consoles, self.kind, self.cred = consoles, kind, cred

    def carry(self, node, where):
        return {"io": self.consoles[where].io, "kind": self.kind, "cred": self.cred}


class Warm(tm.Cluster):
    src_state = tm.Moves.src_state

    def setUp(self):
        tm.Cluster.setUp(self)                                                # (what Moves.setUp does, without inheriting its tests)
        self.ctl.sync.run = lambda cmd: (0, "")
        for mid in ("sat1", "sat2"):
            self.ctl.store.upsert(tm.cs.Member(id=mid, name=mid, addr=tm.SAT_IP if mid == "sat1" else "100.64.0.3", via="100.64.0.1", state="healthy",
                                               caps=dict(tm.CAPS), last_seen=self.clock.t))
        self.a_src = tm.MigAgent(self.ctl, self.clock, "sat1")
        self.mv = mover.Mover(self.ctl, now=self.clock, sleep=lambda s: None, threaded=False)
        self.ctl.placement.set(tm.LAB, 2, "sat1")
        self.agents = {"sat1": self.a_src}
        self.ctl.sleep = lambda s: [a(s) for a in self.agents.values()]
        self.ctl.request("sat1", tm.LAB, 2, "start", lambda: tm.Ops(self.ctl, None).spec("sat1"))
        self.src_state()
        self.ctl.sync.as_of = lambda lab, node: 1.0                       # a copy exists on the master
        self.a1 = WAgent(self.ctl, self.clock, "sat1")
        self.a2 = WAgent(self.ctl, self.clock, "sat2")
        self.a1.states[(tm.LAB, 2)] = ("running", "", None, 7)
        self.agents = {"sat1": self.a1, "sat2": self.a2}
        self.ctl.sleep = lambda s: [a(s) for a in self.agents.values()]
        self.mv.sleep = self.ctl.sleep
        self.src = FakeIOS(running=SAVED + "interface Loopback9\n ip address 9.9.9.9 255.255.255.255\n")      # an unsaved change
        self.dst = FakeIOS(running=SAVED, boot_polls=3)                       # boots from the saved copy
        self.cons = {"sat1": self.src, "sat2": self.dst}

    def go(self, **kw):
        ops = WOps(self.ctl, self.cons, **kw)
        return self.mv.start(tm.LAB, 2, "sat2", "warm", ops), ops

    def assertStayed(self, j):
        self.assertEqual(j["state"], "failed")
        self.assertEqual(self.ctl.placement.member_of(tm.LAB, 2), "sat1")
        d2 = self.ctl.get_desired("sat2")
        self.assertEqual(d2["devices"], [])
        self.assertEqual([w["node"] for w in d2["wipe"]], [2])                # the target dropped its unit and overlay
        self.assertEqual(self.ctl.get_desired("sat1")["devices"][0]["node"], 2)

    # ---- decision
    def test_warm_is_offered_between_members_that_cannot_go_live(self):
        m = self.ctl.store.get("sat2")
        m.caps = {**m.caps, "cpu_vendor": "GenuineIntel"}
        self.ctl.store.upsert(m)
        t = {x["member"]: x for x in self.mv.targets(tm.LAB, 2, tm.Ops(self.ctl, "sat1").spec("sat1"), WOps(self.ctl, self.cons))}
        self.assertEqual((set(t), t["sat2"]["kind"]), ({"sat2"}, "warm"))       # "the master" itself is never a target (review C1)

    # ---- happy path
    def test_unsaved_config_is_on_the_target_and_the_cables_move(self):
        j, ops = self.go()
        self.assertEqual((j["state"], j["pct"]), ("done", 100))
        self.assertEqual(self.ctl.placement.member_of(tm.LAB, 2), "sat2")
        self.assertIn("interface Loopback9", self.dst.run)
        self.assertTrue(carry.same("\n".join(self.dst.run), "\n".join(self.src.run), "ios"))
        d1, d2 = self.ctl.get_desired("sat1"), self.ctl.get_desired("sat2")
        self.assertEqual((d1["devices"], [w["node"] for w in d1["wipe"]]), ([], [2]))
        self.assertEqual(d2["devices"][0]["ports"][0]["net_vni"], 7)          # real ports after the switch
        self.assertIn(("finish",), ops.log)
        self.assertEqual(self.ctl.sync.seed_disks(tm.LAB, 2), [])             # the synced copy is forgotten: a new sync session starts
        self.assertIn("flip_s", j)

    def test_the_source_is_asked_for_a_fresh_copy_and_the_target_boots_unwired(self):
        self.ctl.sync.run = lambda cmd: (0, "")
        part = os.path.join(self.tmp.name, "copy.part")
        open(part, "wb").close()
        self.ctl.sync.receive(tm.LAB, 2, "virtioa.qcow2", "g1", 0, "full", part)     # the source's synced copy
        seen = {}
        orig = self.ctl.desired.put
        self.ctl.desired.put = lambda mid, e: (seen.setdefault(mid, []).append(e), seen.setdefault("also", []).append(self.mv.also(tm.LAB)), orig(mid, e))[1]
        self.go()
        self.assertEqual([a for a in seen["also"] if a], [])                  # a warm copy runs on its own: never pre-wired beside the source
        self.assertTrue(seen["sat1"][0].get("sync_now"))
        first = seen["sat2"][0]
        self.assertNotIn("incoming", first)                                   # a normal start, not a live-migration target
        self.assertEqual(first.get("seed"), ["virtioa.qcow2"], "the warm target boots the copy just synced")   # round 5, d
        self.assertEqual(set(first.get("seed_of") or {}), set(first["seed"]))
        self.assertEqual((first["ports"][0]["net_vni"], first["ports"][0]["net_remotes"]), (None, []))

    def test_nothing_to_carry_types_nothing(self):
        self.src.run = [l for l in SAVED.split("\n") if l]
        j, _ = self.go()
        self.assertEqual(j["state"], "done")
        self.assertNotIn("configure terminal", self.dst.typed)

    # ---- the refusals, each with the source untouched
    def test_disk_written_since_the_copy_began_is_refused_and_quick_is_offered(self):
        orig = self.dst.io

        def io(send=None, wait=3.0, wake=None):
            r = orig(send, wait, wake)
            if self.dst.polls > self.dst.boot_polls:
                self.a1.dirty = 4096                                          # the guest wrote after the copy
            return r
        self.dst.io = io
        j, _ = self.go()
        self.assertStayed(j)
        self.assertTrue(j.get("offer_quick"))
        self.assertIn("quick move", j["reason"])

    def test_a_write_synced_while_the_target_boots_is_refused_too(self):
        """Review round 6 item 1: the source wrote and its copy reached the master while the target booted; at the switch it
        reports dirty 0 (the upload reset it). The extra accepted copy fails the move; the source stays."""
        orig = self.dst.io
        def io(send=None, wait=3.0, wake=None):
            r = orig(send, wait, wake)
            if self.dst.polls == self.dst.boot_polls + 1:
                key = (tm.LAB, 2, "sat1")
                self.ctl.uploads[key] = self.ctl.uploads.get(key, 0) + 1       # an accepted increment from the source
            return r
        self.dst.io = io
        j, _ = self.go()
        self.assertStayed(j)
        self.assertTrue(j.get("offer_quick"))

    def test_a_disk_never_still_is_refused_fast_and_then_offered_quick(self):
        m = self.ctl.store.get("sat2")
        m.caps = {**m.caps, "cpu_vendor": "GenuineIntel"}                    # another maker: the caps rule says warm
        self.ctl.store.upsert(m)
        spec, ops = tm.Ops(self.ctl, "sat1").spec("sat1"), WOps(self.ctl, self.cons)
        kind = lambda: {t["member"]: t for t in self.mv.targets(tm.LAB, 2, spec, ops)}["sat2"]["kind"]
        self.assertEqual(kind(), "warm")
        self.a1.dirty = 4096                                                  # e.g. a vIOS writing its flash every few seconds
        j, _ = self.go()
        self.assertStayed(j)
        self.assertIn("written all the time", j["reason"])
        self.assertEqual(kind(), "quick")                                     # the popup no longer offers what will fail

    def test_a_count_that_does_not_answer_the_moves_ask_is_never_taken_as_clean(self):
        """Audit M-07: the "disk untouched" check read the last pass's count (up to 5 s old) and went on with it when no
        fresh report came. A count not read for this move's ask fails the move (closed), and the source stays."""
        m = self.ctl.store.get("sat2")
        m.caps = {**m.caps, "cpu_vendor": "GenuineIntel"}
        self.ctl.store.upsert(m)
        self.a1.answers = False                                               # dirty 0, but not read for this ask
        self.mv.sleep = lambda s: (setattr(self.clock, "t", self.clock.t + 30), self.ctl.sleep(s))[1]
        j, _ = self.go()
        self.assertStayed(j)

    def test_ready_timeout_aborts(self):
        self.dst.boot_polls = 10 ** 9
        self.mv.sleep = lambda s: (setattr(self.clock, "t", self.clock.t + 30), self.ctl.sleep(s))[1]
        j, _ = self.go()
        self.assertStayed(j)
        self.assertIn("did not come up", j["reason"])

    def test_carry_mismatch_does_not_switch(self):
        self.dst.ignore = True                                                # the target does not take the lines
        j, _ = self.go()
        self.assertStayed(j)
        self.assertIn("did not come out the same", j["reason"])

    def test_the_source_changing_right_before_the_switch_is_carried_again(self):
        self.src.drift = (2, "interface Loopback10", False)                   # a change after the first read (the popup's / the plan's)
        j, _ = self.go()
        self.assertEqual(j["state"], "done")
        self.assertIn("interface Loopback10", self.dst.run)

    def test_a_source_that_never_settles_aborts_after_two_rounds(self):
        self.src.drift = (2, "interface Loopback10", True)                    # a different line on every read
        j, _ = self.go()
        self.assertStayed(j)
        self.assertIn("kept changing", j["reason"])

    def test_credentials_missing_is_said_in_the_popup_and_the_move_still_works(self):
        self.src, self.dst = FakeIOS(login=True), FakeIOS(login=True, boot_polls=3)
        self.cons = {"sat1": self.src, "sat2": self.dst}
        m = self.ctl.store.get("sat2")
        m.caps = {**m.caps, "cpu_vendor": "GenuineIntel"}                      # a warm move (live would keep RAM: nothing lost)
        self.ctl.store.upsert(m)
        self.assertEqual(self.mv.carry_state(WOps(self.ctl, self.cons), 2, "sat1")[0], "cannot")
        t = {x["member"]: x for x in self.mv.targets(tm.LAB, 2, tm.Ops(self.ctl, "sat1").spec("sat1"), WOps(self.ctl, self.cons))}
        self.assertEqual(t["sat2"]["unsaved"], "Changes not saved on this device will be lost.")
        self.assertEqual(self.src.typed, [])                                  # never typed anything: no guessing

    def test_stored_credentials_are_used_for_that_node_only(self):
        self.src = FakeIOS(login=True, running=SAVED + "x1\n")
        self.cons["sat1"] = self.src
        st, r = self.mv.carry_state(WOps(self.ctl, self.cons, cred={"user": "admin", "password": "secret"}), 2, "sat1")
        self.assertEqual(st, "carry")

    def test_unknown_device_type_is_cannot(self):
        self.assertEqual(self.mv.carry_state(WOps(self.ctl, self.cons, kind=None), 2, "sat1")[0], "cannot")

    def test_cancel_at_every_step_leaves_the_source_alone(self):
        for n in range(1, 40):
            self.setUp()
            calls = []
            base = self.mv.sleep

            def sleeper(s, n=n, calls=calls, base=base):
                calls.append(1)
                if len(calls) == n:
                    self.mv.cancel(tm.LAB, 2)
                base(s)
            self.mv.sleep = sleeper
            self.mv.jobs.clear()
            j, _ = self.go()
            if j["state"] == "failed":
                self.assertStayed(j)
                self.assertIn("Cancelled", j["reason"], n)
            else:
                self.assertEqual(self.ctl.placement.member_of(tm.LAB, 2), "sat2")

    def test_quick_move_reads_before_the_stop_and_types_after_the_boot(self):
        ops = WOps(self.ctl, self.cons)
        j = self.mv.start(tm.LAB, 2, "sat2", "quick", ops)
        self.assertEqual(j["state"], "done")
        self.assertNotIn("notice", j)
        self.assertIn("interface Loopback9", self.dst.run)

    def test_committed_junos_quick_move_needs_no_target_prompt(self):
        self.src.io = set_console
        self.dst.boot_polls = 10 ** 6
        ops = WOps(self.ctl, self.cons, kind="junos")
        j = self.mv.start(tm.LAB, 2, "sat2", "quick", ops)
        self.assertEqual((j["state"], self.ctl.placement.member_of(tm.LAB, 2)), ("done", "sat2"))
        self.assertEqual(self.dst.polls, 0)
        self.assertNotIn("notice", j)
        self.assertIsNone(reapply.kept(tm.LAB, 2))

    def test_junos_move_tile_needs_no_console_credentials(self):
        self.cons["sat1"] = FakeIOS(login=True)
        ops = WOps(self.ctl, self.cons, kind="junos")
        tiles = {t["member"]: t for t in self.mv.targets(tm.LAB, 2, ops.spec("sat1"), ops)}
        self.assertEqual(tiles["sat2"].get("unsaved", ""), "")
        self.assertEqual(self.cons["sat1"].polls, 0)

    def test_junos_carry_state_needs_no_console_endpoint(self):
        import xml.etree.ElementTree as ET
        from types import SimpleNamespace
        import placement
        xml = '<lab><topology><nodes><node id="2" template="vmx"/></nodes><networks/></topology></lab>'
        lab = SimpleNamespace(tree=ET.ElementTree(ET.fromstring(xml)))
        ops = placement.LabOps(None, None, self.ctl, lab, tm.LAB, {"tenant": 0}, None)
        self.assertEqual(self.mv.carry_state(ops, 2, "sat1"), ("none", None))

    def test_a_target_booted_to_user_mode_is_enabled_then_carried(self):
        self.dst.user = True                                                 # a freshly booted IOS console sits at `R1>`
        j = self.mv.start(tm.LAB, 2, "sat2", "quick", WOps(self.ctl, self.cons))
        self.assertEqual(j["state"], "done")
        self.assertNotIn("notice", j)
        self.assertIn("enable", self.dst.typed)
        self.assertIn("interface Loopback9", self.dst.run)

    def test_an_enable_password_comes_only_from_what_the_user_stored(self):
        self.dst.user, self.dst.enable_pw = True, "secret"
        j = self.mv.start(tm.LAB, 2, "sat2", "quick", WOps(self.ctl, self.cons))
        self.assertIn("could not be restored", j["notice"])                 # nothing stored: never guessed
        self.assertNotIn("secret", self.dst.typed)

    def test_the_stored_password_opens_enable(self):
        self.dst.user, self.dst.enable_pw = True, "secret"
        j = self.mv.start(tm.LAB, 2, "sat2", "quick", WOps(self.ctl, self.cons, cred={"user": "admin", "password": "secret"}))
        self.assertNotIn("notice", j)
        self.assertIn("interface Loopback9", self.dst.run)

    def test_a_device_still_booting_is_not_remembered_as_cannot_carry(self):
        self.src.boot_polls = 10 ** 6
        ops = WOps(self.ctl, self.cons)
        self.assertEqual(self.mv.carry_cached(tm.LAB, 2, ops, "sat1"), "starting")
        self.assertNotIn((tm.LAB, 2), self.mv.carry_seen)
        self.src.boot_polls = 0
        self.assertEqual(self.mv.carry_cached(tm.LAB, 2, ops, "sat1"), "carry")

    def test_a_target_silent_for_seconds_after_the_paste_is_not_a_failure(self):
        self.dst.mute = 8                                                    # more than the 3 empty reads one command allows
        j = self.mv.start(tm.LAB, 2, "sat2", "quick", WOps(self.ctl, self.cons))
        self.assertEqual(j["state"], "done")
        self.assertNotIn("notice", j)
        self.assertIn("interface Loopback9", self.dst.run)

    def test_unchanged_banners_are_not_retyped_and_never_compared_line_by_line(self):
        import carry
        run = "hostname R1\nbanner exec ^C\nHello\nworld^C\nbanner motd ^CHi^C\ninterface Lo9\n ip address 9.9.9.9 255.255.255.255\nend"
        saved = "hostname R1\nbanner exec ^C\nHello\nworld^C\nbanner motd ^COld^C\nend"
        t = carry.to_type(run, saved, "ios")
        self.assertNotIn("banner exec", t)                                   # the target boots with it already
        self.assertIn("banner motd ^CHi^C", t)                               # an unsaved banner change is still carried
        wrapped = run.replace("Hello\nworld", "Hello world, printed back wrapped")
        self.assertTrue(carry.same(run, wrapped, "ios"))                     # IOS rewraps long banners: not a difference

    def test_only_the_difference_is_typed_sections_whole(self):
        j = self.mv.start(tm.LAB, 2, "sat2", "quick", WOps(self.ctl, self.cons))
        self.assertEqual(j["state"], "done")
        self.assertNotIn("notice", j)
        typed = [t for t in self.dst.typed if t not in ("configure terminal", "end", "\x1a", "terminal length 0", "show running-config",
                                                      "show startup-config", "enable")]
        self.assertEqual(typed, ["interface Loopback9", " ip address 9.9.9.9 255.255.255.255"])    # not the whole config again

    def test_the_exec_banner_printed_on_connect_is_not_config(self):
        box = "*****\n* IOSv is strictly limited to use for evaluation *\n*****\n"
        self.src.noise = self.dst.noise = box                                # every console session starts with it
        j = self.mv.start(tm.LAB, 2, "sat2", "quick", WOps(self.ctl, self.cons))
        self.assertEqual(j["state"], "done")
        self.assertNotIn("notice", j)
        self.assertIn("interface Loopback9", self.dst.run)
        self.assertNotIn("* IOSv is strictly limited to use for evaluation *", self.dst.run)

    def test_a_banner_is_retyped_with_a_real_delimiter(self):
        import carry
        got = carry.typable(["hostname R1", "banner exec ^C", "Line one #x", "line two^C", "banner motd ^CHi^C", "interface Gi0/0"])
        self.assertEqual(got, ["hostname R1", "banner exec %", "Line one #x", "line two", "%", "banner motd #Hi#", "interface Gi0/0"])
        self.assertNotIn("^C", "\n".join(got))                               # `^` as delimiter swallowed the rest of the config
        got = carry.typable(["banner motd ^C#%~|@!&* all of them^C"])    # Antigravity 12: StopIteration before
        self.assertEqual(got, ['banner motd "#%~|@!&* all of them"'])

    def test_quick_move_says_so_when_the_restore_fails(self):
        self.dst.ignore = True
        j = self.mv.start(tm.LAB, 2, "sat2", "quick", WOps(self.ctl, self.cons))
        self.assertEqual(j["state"], "done")                                   # the move happened; the loss is said, never hidden
        self.assertIn("could not be restored", j["notice"])
        self.assertIn("interface Loopback9", reapply.kept(tm.LAB, 2)["running"])

    def test_a_target_that_fails_to_start_aborts(self):
        self.a2.states = {}
        orig = self.ctl._await
        self.ctl._await = lambda *a, **k: {"ok": False, "reason": "no room"}
        j, _ = self.go()
        self.ctl._await = orig
        self.assertStayed(j)


class Normalise(unittest.TestCase):
    def test_ios_drops_timestamps_and_banners(self):
        a = "Building configuration...\nCurrent configuration : 1234 bytes\n! Last configuration change at 10:11:12 UTC\nhostname R1\nend\nR1#"
        b = "Building configuration...\nCurrent configuration : 999 bytes\n! Last configuration change at 22:00:01 UTC\nhostname R1\nend\nR1#"
        self.assertTrue(carry.same(a, b, "ios"))
        self.assertFalse(carry.same(a, b.replace("R1\n", "R2\n"), "ios"))

    def test_nxos_header_comments_are_ignored(self):
        a = "!Command: show running-config\n!Time: Mon Nov 22 10:00:00 2026\nhostname S1"
        b = "!Command: show running-config\n!Time: Tue Nov 23 11:00:00 2026\nhostname S1"
        self.assertTrue(carry.same(a, b, "nxos"))

    def test_junos_set_lines_compare_in_any_order(self):
        a = "set system host-name v1\nset interfaces ge-0/0/0 unit 0 family inet address 1.1.1.1/24"
        b = "set interfaces ge-0/0/0 unit 0 family inet address 1.1.1.1/24\nset system host-name v1"
        self.assertTrue(carry.same(a, b, "junos"))
        self.assertFalse(carry.same(a, b + "\nset x y", "junos"))

    def test_vyos_and_mikrotik_sort_too(self):
        self.assertTrue(carry.same("set a 1\nset b 2", "set b 2\nset a 1", "vyos"))
        self.assertTrue(carry.same("# jan/02/2026 10:00:00 by RouterOS\n/ip address add a", "# jan/03/2026 by RouterOS\n/ip address add a", "mikrotik"))

    def test_asa_checksum_and_saved_markers(self):
        a = ": Saved\nASA Version 9.12\nhostname fw\nCryptochecksum:abc"
        b = ": Saved\nASA Version 9.12\nhostname fw\nCryptochecksum:def"
        self.assertTrue(carry.same(a, b, "asa"))

    def test_forti_header_and_eos_header(self):
        self.assertTrue(carry.same("#config-version=FGVM-7.0:opmode=0\nconfig system global", "#config-version=FGVM-7.2:opmode=0\nconfig system global", "forti"))
        self.assertTrue(carry.same("! Command: show running-config\n! device: sw1\nhostname sw1", "! Command: x\n! device: sw2\nhostname sw1", "eos"))

    def test_echoed_command_is_dropped(self):
        self.assertTrue(carry.same("show running-config\nhostname R1\nR1#", "hostname R1", "ios"))


class Kinds(unittest.TestCase):
    def test_template_names(self):
        for t, k in (("vios", "ios"), ("viosl2", "ios"), ("iol", "ios"), ("csr1000vng", "ios"), ("nxosv9k", "nxos"), ("veos", "eos"), ("asav", "asa"),
                     ("vsrx", "junos"), ("vmx", "junos"), ("vqfx", "junos"), ("fortinet", "forti"), ("vyos", "vyos"), ("mikrotik", "mikrotik"), ("vpcs", "vpcs")):
            self.assertEqual(carry.kind_of(t), k, t)
        self.assertIsNone(carry.kind_of("linux"))
        self.assertIsNone(carry.kind_of(None))

    def test_needs_carry(self):
        self.assertFalse(carry.needs_carry(SAVED, SAVED, "ios"))
        self.assertTrue(carry.needs_carry(SAVED + "x", SAVED, "ios"))
        self.assertFalse(carry.needs_carry("config x", "", "forti"))           # saved on every change

    def test_plan_for_types_and_logins(self):
        self.assertEqual(carry.plan(None, None, None)[0], "cannot")
        self.assertEqual(carry.plan(FakeIOS().io, "ios", None)[0], "none")
        self.assertEqual(carry.plan(FakeIOS(running=SAVED + "x\n").io, "ios", None)[0], "carry")
        self.assertEqual(carry.plan(FakeIOS(login=True).io, "ios", None)[0], "cannot")

    def test_kinds_without_carry_skip_the_console_even_when_locked(self):
        for kind in ("junos", "forti", "mikrotik", "vpcs"):
            with self.subTest(kind=kind):
                console = FakeIOS(login=True)
                self.assertEqual(carry.plan(console.io, kind, None), ("none", ""))
                self.assertEqual(console.polls, 0)
                self.assertFalse(carry.needs_carry("set system host-name router", "", kind))

    def test_junos_commit_is_on_disk_but_vyos_commit_may_still_need_save(self):
        for kind, state in (("junos", "none"), ("vyos", "carry")):
            with self.subTest(kind=kind):
                cfg = carry.Carrier(set_console, kind).read()
                self.assertEqual(cfg["saved"], cfg["running"] if kind == "junos" else "")
                self.assertEqual(carry.plan(set_console, kind, None)[0], state)

    def test_separate_startup_config_is_compared_for_each_kind(self):
        for kind in ("ios", "nxos", "eos", "asa"):
            with self.subTest(kind=kind):
                self.assertFalse(carry.needs_carry(SAVED, SAVED, kind))
                self.assertTrue(carry.needs_carry(SAVED + "interface Loopback9\n", SAVED, kind))


if __name__ == "__main__":
    unittest.main()

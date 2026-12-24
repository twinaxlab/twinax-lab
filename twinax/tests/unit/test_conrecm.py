import base64, os, sys, threading, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import conrecm

LAB = "9858adcd-0000-4000-8000-000000000001"


class Calls(unittest.TestCase):
    def test_the_port_to_dial_is_the_recorders_when_it_holds_the_console(self):
        self.assertEqual(conrecm.front(32907, call=lambda req: {"ok": True, "serve": 20111}), 20111)
        self.assertEqual(conrecm.front(32907, call=lambda req: {"ok": True, "serve": None}), 32907)
        self.assertEqual(conrecm.front(32907, call=lambda req: {"ok": False, "error": "unknown op 'front'"}), 32907)      # an older recorder
        self.assertEqual(conrecm.front(32907, call=lambda req: None), 32907)                                               # no recorder

    def test_tidy_ends_what_has_no_device_and_removes_a_deleted_lab_on_the_second_pass(self):
        gone, seen = "9858adcd-0000-4000-8000-000000000009", []
        devs = [{"lab": LAB, "node": 1, "tag": None, "connected": False, "age": 500},            # ours, no device: ended
                {"lab": LAB, "node": 2, "tag": None, "connected": False, "age": 5},              # being started
                {"lab": LAB, "node": 3, "tag": None, "connected": False, "age": 500},            # running, console not up yet
                {"lab": LAB, "node": 4, "tag": "twinax-agent", "connected": False, "age": 500}]    # the agent's own
        def call(req):
            seen.append(req)
            return {"list": {"ok": True, "devices": devs}, "labs": {"ok": True, "labs": [LAB, gone]}}.get(req["op"], {"ok": True})
        conrecm._gone.clear()
        self.assertEqual(conrecm.tidy({(LAB, 3)}, {LAB}, call=call), (1, 0))
        self.assertEqual([r for r in seen if r["op"] == "detach"], [{"op": "detach", "lab": LAB, "node": 1, "end": True}])
        self.assertEqual(conrecm.tidy({(LAB, 3)}, set(), call=call), (1, 0))                      # no lab list: nothing is concluded from it
        self.assertEqual(conrecm.tidy({(LAB, 3)}, {LAB}, call=call), (1, 0))                      # missing once (again): not yet
        self.assertEqual(conrecm.tidy({(LAB, 3)}, {LAB}, call=call), (1, 1))
        self.assertEqual([r for r in seen if r["op"] == "remove_lab"], [{"op": "remove_lab", "lab": gone}])
        self.assertEqual(conrecm.tidy(set(), {LAB}, call=lambda req: None), (0, 0))               # no recorder

    def test_the_record_of_a_lab_whose_file_is_away_stays_as_long_as_its_disks_and_a_deleted_lab_s_goes(self):
        """Audit 67: a lab file away for 2 minutes was missing on two passes a minute apart: the console record of its stopped
        devices went, while the cluster keeps its disks (listed 10 min, then noted as gone for 7 days)."""
        import threading, types
        from unittest.mock import patch
        away, listed, noted, deleted = [f"9858adcd-0000-4000-8000-00000000000{i}" for i in (2, 3, 4, 5)]
        seen = []
        def call(req):
            seen.append(req)
            return {"list": {"ok": True, "devices": []}, "labs": {"ok": True, "labs": [LAB, away, listed, noted, deleted]}}.get(req["op"], {"ok": True})
        ctl = types.SimpleNamespace(_labs_lock=threading.RLock(),
                                    _labs={"list": [listed, away], "seen": {away: 1.0}, "gone": {noted: 1.0}, "deleted": {deleted: 1.0}})
        real = conrecm.tidy
        def tick():
            conrecm._tidied[0] = 0.0
            conrecm.tick()
        conrecm._gone.clear()
        with patch.dict(sys.modules, {"core": types.SimpleNamespace(lab_paths=lambda: {LAB: "/x.yaml"}),
                                      "cluster": types.SimpleNamespace(CTL=ctl)}), \
                patch.object(conrecm, "tidy", lambda running, labs: real(running, labs, call=call)):
            for _ in range(3):
                tick()
        self.assertEqual({r["lab"] for r in seen if r["op"] == "remove_lab"}, {deleted})      # (this recorder lists it on each pass)

    def test_no_recorder_means_none_false_and_a_sentence_never_an_error(self):
        none = lambda req: None
        self.assertFalse(conrecm.detach(LAB, 11, call=none))
        self.assertFalse(conrecm.remove(LAB, 11, call=none))
        self.assertEqual(conrecm.read_local(LAB, 11, call=none), {"missing": conrecm.MISSING})

    def test_the_record_of_this_servers_own_agent_is_read_here_not_asked_for_by_heartbeat(self):
        """One recorder serves both. Another machine's record is asked of that machine."""
        import types
        from unittest.mock import patch
        asked = []
        ctl = types.SimpleNamespace(placement=types.SimpleNamespace(member_of=lambda lab, n: {1: "master", 2: "own", 3: "sat1"}[int(n)]),
                                    _own_agent_id=lambda: "own", console_read=lambda mid, *a: asked.append(mid) or {"boot": 1})
        with patch.dict(sys.modules, {"cluster": types.SimpleNamespace(CTL=ctl)}), \
                patch.object(conrecm, "read_local", lambda lab, n, *a: asked.append("here") or {"boot": 1}):
            for n in (1, 2, 3):
                conrecm.read(LAB, n)
            self.assertEqual(asked, ["here", "here", "sat1"])
            self.assertEqual([conrecm.here(LAB, n) for n in (1, 2, 3)], [True, True, False])
            ctl._own_agent_id = lambda: None                                 # not known which one is ours: asked as before
            conrecm.read(LAB, 2)
        self.assertEqual(asked, ["here", "here", "sat1", "own"])

    def test_in_a_move_each_machines_console_is_judged_by_its_own_record(self):
        """Readers 12-15, V2: the placement is the source until the switch: the target, at its prompt, was judged by the line
        somebody had left on the source, and the move ended after 240 s."""
        import types
        from unittest.mock import patch
        M = lambda mid, addr, dial="": types.SimpleNamespace(id=mid, addr=addr, dial=dial)
        row = lambda n: {"running": [{"lab": LAB, "node": 1, "rec": True, "rec_bytes": n}]}
        placed, asked = ["master"], []
        ctl = types.SimpleNamespace(placement=types.SimpleNamespace(member_of=lambda lab, n: placed[0]), _own_agent_id=lambda: "own",
                                    store=types.SimpleNamespace(all=lambda: [M("own", "192.0.2.1", "127.0.0.1"), M("sat1", "192.0.2.11"), M("sat2", "192.0.2.12")]),
                                    reports={"own": row(10), "sat1": row(11), "sat2": row(12)},
                                    console_read=lambda mid, *a: asked.append(mid) or {"boot": 1})
        with patch.dict(sys.modules, {"cluster": types.SimpleNamespace(CTL=ctl)}), \
                patch.object(conrecm, "read_local", lambda lab, n, *a: asked.append("here") or {"boot": 1}):
            for placed[0] in ("master", "own", "sat1", "sat2"):
                for host, where, size in (("127.0.0.1", "here", None), ("192.0.2.1", "here", None), ("192.0.2.11", "sat1", 11), ("192.0.2.12", "sat2", 12)):
                    del asked[:]
                    conrecm.read(LAB, 1, target=(host, 5))
                    self.assertEqual((asked, conrecm.here(LAB, 1, (host, 5)), conrecm.length(LAB, 1, (host, 5))), ([where], where == "here", size), placed)
                    self.assertTrue(conrecm.served(LAB, 1, (host, 5)))
            placed[0] = "sat1"
            del asked[:]
            conrecm.read(LAB, 1, target=("fw.example", 5))                        # an address that is in no row: the placement's
            conrecm.read(LAB, 1)
            self.assertEqual(asked, ["sat1", "sat1"])
            ctl.reports["sat2"] = {"running": [{"lab": LAB, "node": 1}]}          # a machine without a recorder: never asked to replay
            self.assertFalse(conrecm.served(LAB, 1, ("192.0.2.12", 5)))

    def test_read_decodes_the_bytes(self):
        call = lambda req: {"ok": True, "boot": 2, "boots": [1, 2], "offset": 0, "next": 5, "data": base64.b64encode(b"hello").decode(), "first_line": "hello", "info": []}
        got = conrecm.read_local(LAB, 11, call=call)
        self.assertEqual((got["data"], got["boot"], got["boots"], got["next"]), (b"hello", 2, [1, 2], 5))


class News(unittest.TestCase):
    """Owner, 12-20: the console mark came back on his switch every ten idle minutes, with nothing to read when he opened it."""
    OUT = b"\r\n*Dec 20 18:40:01.123: %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down\r\n"
    IDLE = b"\r\n" * 33 + b"DSW con0 is now available\r\n" + b"\r\n" * 5 + b"Press RETURN to get started.\r\n\r\n"

    def setUp(self):
        conrecm._news.clear(); conrecm._news_off[0] = 0.0
        self.asked, self.info = 0, {}

    def end(self, rec, size=None, now=100.0, **file):
        """news_end with a recorder whose boot holds `rec` (None = it does not answer); `size` = what was printed in all."""
        size = size if size is not None else len(rec)
        def call(req, timeout=5.0):
            self.asked += 1
            if rec is None: return None
            page = rec[req["offset"]:req["offset"] + req["limit"]]
            return {"ok": True, "boot": 2, "offset": req["offset"], "next": req["offset"] + len(page), "info": [{"n": 1, "dropped": 7, "off": True}, {"n": 2, **file}],
                    "data": base64.b64encode(page.replace(b"\xff\xf1", b"")).decode()}           # a telnet console's option bytes are never in the text
        with patch.object(conrecm.conrecd, "call", call):
            return conrecm.news_end(LAB, 6, size, now=now)

    def test_an_idle_console_is_no_news_and_a_message_is(self):
        said = b"DSW#show clock\r\n18:39\r\n"
        at = self.end(said)
        self.assertEqual(at, len(said))
        self.assertEqual(self.end(said + b"DSW#" + self.IDLE), at)
        self.assertEqual(self.end(said + b"DSW#" + self.IDLE + b"\r\n\r\nDSW>" + self.IDLE), at, "again ten minutes later")
        more = said + b"DSW#" + self.IDLE + self.OUT
        self.assertEqual(self.end(more), len(more))
        self.assertEqual(self.end(more + self.IDLE), len(more), "the message stays to be read after the console went idle")

    def test_a_console_that_waits_at_a_prompt_has_booted(self):
        """Owner 12-24: an Ubuntu at its login prompt still showed Booting (its type has no ready line, so a time was guessed)."""
        boot = b"[  OK  ] Started ssh.service\r\n\r\nUbuntu 24.04.4 LTS webserver tty1\r\n\r\n"
        self.end(boot)
        self.assertFalse(conrecm.at_prompt(LAB, 6), "still printing its boot")
        self.end(boot + b"webserver login: ")
        self.assertTrue(conrecm.at_prompt(LAB, 6))
        self.end(boot + b"webserver login: " + b"\x07 \r")
        self.assertTrue(conrecm.at_prompt(LAB, 6), "a bell and blanks after it are no new line: what was found stands")
        self.end(boot + b"webserver login: root\r\nPassword: \r\nroot@webserver:~# ")
        self.assertTrue(conrecm.at_prompt(LAB, 6))
        self.end(boot + b"webserver login: root\r\nPassword: \r\nroot@webserver:~# reboot\r\n[ 9.1] reboot: Restarting system\r\n")
        self.assertFalse(conrecm.at_prompt(LAB, 6), "printing again after the prompt")
        self.end(b"SeaBIOS (version 1.16)\r\n")
        self.assertFalse(conrecm.at_prompt(LAB, 6), "a new boot starts unknown")
        self.assertFalse(conrecm.at_prompt(LAB, 99), "a device never judged")

    def test_a_line_read_half_printed_is_judged_again_when_it_is_whole(self):
        said = b"hello there\r\n"
        self.assertEqual(self.end(said + b"DSW con0 is now avai"), len(said) + 20)
        self.assertEqual(self.end(said + b"DSW con0 is now available\r\n"), len(said))
        self.assertEqual(self.end(said + b"DSW con0 is now available\r\nProceed? [confirm]"), len(said) + 27 + 18, "a question waits without a line end")

    def test_what_counts_as_idle(self):
        for text in (b"ios con0/RP0/CPU0 is now available", b"Press ENTER to get started", b"pc1 login: ", b"Password:", b"VPCS> ", b"[root@srv ~]# ", b"DSW(config-if)#",
                     b"<HUAWEI>", b"admin@fw:~$", b"\x1b[0m\x1b[2K", b"\x1b]0;title\x07", b"\x1b]0;t\x1b\\", b"\x07 \r", b""):
            self.assertFalse(conrecm.says(text + b"\r\n"), text)
        for text in (b"%SYS-5-RESTART: System restarted", b"Proceed with reload? [confirm]", b"disk is 99% full", b"DSW#reload", b"Login incorrect", b"kernel panic", b"<b>x</b>"):
            self.assertTrue(conrecm.says(text), text)

    def test_a_long_idle_tail_gives_no_mark_also_after_the_service_was_restarted(self):
        said = b"hello there\r\n"
        at, night = self.end(said), said + self.IDLE * 120                         # more than one look reads
        self.assertEqual(self.end(night), at)
        conrecm._news.clear()
        self.assertLessEqual(self.end(night + self.IDLE), at, "never past what a browser has seen")
        self.assertEqual(self.end(b"booting\r\n"), len(b"booting\r\n"))          # a new boot: its record starts again

    def test_a_record_cut_to_its_bound_still_tells_its_newest_message(self):
        """Review 12-20: the size counts what was printed, the read asks for a place in the file: past the end of a cut one."""
        gap = conrecm.conrecd.conrec.GAP
        for file, lost in (({"dropped": 3000000}, 3000000 - len(gap)), ({"dropped": 0, "lost": 50000}, 50000), ({"dropped": 90000, "lost": 50000}, 140000 - len(gap))):
            conrecm._news.clear()
            rec = b"first\r\n" + (gap if file["dropped"] else b"") + b"debug line\r\n" * 2000 + self.IDLE
            at = self.end(rec, len(rec) + lost, **file)
            self.assertEqual(at, len(rec) + lost - len(self.IDLE), file)
            self.assertEqual(self.end(rec + self.IDLE, len(rec) + lost + len(self.IDLE), **file), at)
            more = rec + self.IDLE + self.OUT
            self.assertEqual(self.end(more + self.IDLE, len(more) + lost + len(self.IDLE), **file), len(more) + lost)

    def test_a_boot_not_recorded_for_a_while_counts_whole_as_before(self):
        self.assertEqual(self.end(b"", 700, off=True), 700)
        self.assertEqual(self.end(b"", 900, off=True), 900)

    def test_a_telnet_consoles_option_bytes_never_move_the_end(self):
        said, nop = b"\xff\xf1" * 300 + b"hello there\r\n", b"\xff\xf1"
        at = self.end(said)
        for n in range(1, 60):
            self.assertEqual(self.end(said + (self.IDLE + nop * 100) * n), at, n)

    def test_a_read_that_fails_keeps_what_was_said_and_is_asked_again(self):
        said = b"hello there\r\n"
        at = self.end(said)
        self.assertIsNone(self.end(None, 400))                                    # the app keeps the mark as it was
        asked = self.asked
        self.assertIsNone(self.end(said + self.IDLE, now=101.0))
        self.assertEqual(self.asked, asked, "asked again at once")
        self.assertEqual(self.end(said + self.IDLE, now=131.0), at)
        with patch.object(conrecm.conrecd, "call", lambda *a, **k: self.fail("a silent recorder was asked for every device")):
            conrecm._news_off[0] = 200.0
            self.assertIsNone(conrecm.news_end(LAB, 7, 80, now=150.0))            # nothing false is said of one never read either

    def test_the_same_length_is_read_once(self):
        self.end(b"a line\r\n"); self.end(b"a line\r\n")
        self.assertEqual(self.asked, 1)

    def test_another_machines_record_is_read_behind_the_poll(self):
        go, rec, asks = threading.Event(), b"a message\r\n" + self.IDLE, []
        def read(lab, node, boot, offset, limit):
            asks.append(offset); go.wait(5)
            return {"data": rec[offset:], "offset": offset, "next": len(rec), "boot": 1, "info": []}
        with patch.object(conrecm, "here", lambda *a: False), patch.object(conrecm, "read", read):
            self.assertIsNone(conrecm.news_end(LAB, 6, len(rec)))
            self.assertIsNone(conrecm.news_end(LAB, 6, len(rec)))                 # still being read, and asked once
            go.set()
            [x.join(5) for x in threading.enumerate() if x.name == "twinax-news"]
            self.assertEqual(conrecm.news_end(LAB, 6, len(rec)), len(b"a message\r\n"))
        self.assertEqual(len(asks), 1)


if __name__ == "__main__":
    unittest.main()

"""Agent side of a live migration (plan 5) with a fake QMP: happy path, abort at each step, cancel, lease, master gone."""
import os, sys, tempfile, unittest, unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
import migrate, sync as syncmod  # noqa: E402

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
DEV = {"lab": LAB, "node": 2}


def ev(name, **data):
    return {"event": name, "data": data}


class FakeQmp:
    """cmd() records; `after[cmd]` = events that arrive once that command was sent; `fail[cmd]` = QmpError."""
    def __init__(self, after=None, fail=None, reply=None):
        self.sent, self.after, self.fail, self.queue, self.closed = [], after or {}, fail or {}, [], False
        self.reply = reply or {}

    def cmd(self, name, args=None, timeout=10.0):
        self.sent.append((name, args or {}))
        if name in self.fail:
            raise syncmod.QmpError(f"{name}: {self.fail[name]}")
        self.queue += self.after.get(name, [])
        return self.reply.get(name, {})

    def next_event(self, timeout):
        return self.queue.pop(0) if self.queue else None

    def close(self):
        self.closed = True

    def names(self):
        return [n for n, _ in self.sent]


SOURCE_OK = {"blockdev-mirror": [ev("BLOCK_JOB_READY", device="twinax-mig-nd0")],
             "migrate": [ev("MIGRATION", status="active"), ev("MIGRATION", status="pre-switchover")],
             "block-job-cancel": [ev("BLOCK_JOB_COMPLETED", device="twinax-mig-nd0")],
             "migrate-continue": [ev("MIGRATION", status="completed")]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        for f in ("ca.pem", "cert.pem", "key.pem"):
            open(os.path.join(self.tmp, f), "w").write("x")
        self.now, self.aborted, self.ok = [0.0], [], [True]

    def mig(self, q, role="source", **entry):
        e = {"id": "m" * 12, "lab": LAB, "node": 2, "role": role, "disks": ["nd0"], "peer": "10.0.0.2", "bind": "10.0.0.2", "port": 49200,
             "nbd_port": 49201, "peer_cn": "member-b", "bw": 5 << 20, "lease_s": 300, **entry}
        m = migrate.Migrator(lambda lab, node: os.path.join(self.tmp, "w"), self.tmp, lambda: self.ok[0], lambda sock: q,
                             lambda: self.now[0], lambda lab, node: self.aborted.append((lab, node)), threaded=False)
        m.apply([e], [DEV])
        return m, m.report()[0]


class Agy(Base):
    """The last auditor's findings on a live move (A-22 to A-24)."""
    def test_a_silence_of_an_earlier_move_is_not_counted_for_the_next(self):
        self.ok[0] = False
        q = FakeQmp(dict(SOURCE_OK))
        q.next_event = lambda timeout: self.now.__setitem__(0, self.now[0] + 60)      # nothing comes; a minute goes by
        m, row = self.mig(q)
        self.assertEqual((row["state"], row["reason"]), ("failed", "the server stopped answering"))
        self.now[0], m.qmp = 500.0, lambda sock: FakeQmp(SOURCE_OK)
        m.apply([{**m.jobs["m" * 12].e, "id": "n" * 12}], [DEV])                      # heartbeats lost for a moment only
        self.assertEqual({r["id"][0]: r["state"] for r in m.report()}["n"], "switched")

    def test_a_cancel_after_the_handover_never_runs_the_device_twice(self):
        q, held = FakeQmp(SOURCE_OK), {}
        real = q.cmd
        def cmd(name, args=None, timeout=10.0):
            got = real(name, args, timeout)
            if name == "migrate-continue":
                held["m"].jobs["m" * 12].cancel.set()
            return got
        q.cmd = cmd
        check = migrate.Migrator._check
        with unittest.mock.patch.object(migrate.Migrator, "_check", lambda s, j: (held.__setitem__("m", s), check(s, j))[1]):
            m, row = self.mig(q)
        self.assertEqual((row["state"], "cont" in q.names()), ("switched", False))

    def test_a_move_that_went_through_before_the_cancel_did_is_not_resumed_here(self):
        q = FakeQmp({**SOURCE_OK, "migrate-continue": [ev("MIGRATION", status="failed")]})
        real = q.cmd
        q.cmd = lambda name, args=None, timeout=10.0: (real(name, args, timeout), {"status": "postmigrate" if "migrate_cancel" in q.names() else "finish-migrate"})[name == "query-status"]
        m, row = self.mig(q)
        self.assertEqual((row["state"], "cont" in q.names()), ("switched", False))

    def test_a_refused_certificate_object_leaves_no_copy_of_the_key(self):
        for role in ("source", "target"):
            self.mig(FakeQmp(fail={"object-add": "Duplicate ID"}), role=role)
            self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith("tls-")], [], role)


class Source(Base):
    def test_happy_path_orders_the_steps_and_ends_switched(self):
        q = FakeQmp(SOURCE_OK)
        m, r = self.mig(q)
        self.assertEqual((r["state"], r["pct"]), ("switched", 100))
        n = q.names()
        order = ["object-add", "blockdev-add", "blockdev-mirror", "migrate-set-capabilities", "migrate-set-parameters", "migrate", "block-job-cancel", "migrate-continue"]
        self.assertEqual([x for x in n if x in order], order)
        self.assertNotIn("block-job-complete", n)                  # never pivot the source onto the target's disk
        self.assertLess(n.index("blockdev-del"), n.index("migrate-continue"))   # the target's export is let go before the switch
        caps = dict(q.sent)["migrate-set-capabilities"]["capabilities"]
        self.assertIn({"capability": "pause-before-switchover", "state": True}, caps)
        params = dict(q.sent)["migrate-set-parameters"]
        self.assertEqual((params["max-bandwidth"], params["downtime-limit"], params["tls-creds"], params["tls-hostname"]), (5 << 20, 300, "twinaxtls-c", "member-b"))
        self.assertEqual(dict(q.sent)["migrate"]["uri"], "tcp:10.0.0.2:49200")
        self.assertEqual(dict(q.sent)["blockdev-add"]["tls-hostname"], "member-b")
        self.assertTrue(q.closed)
        self.assertEqual(self.aborted, [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, f"tls-{'m' * 8}")), "the key copy is removed")

    def test_a_disk_copy_in_flight_is_cancelled_before_the_mirror(self):
        """Review 12-11, item 5: the copies have their own QMP socket, so one can be under way when a Move starts: it is
        cancelled first, never a mirror beside a backup job on the same disk."""
        class Busy(FakeQmp):
            jobs = [[{"device": "twinax-nd0"}], []]
            def cmd(self, name, args=None, timeout=10.0):
                r = super().cmd(name, args, timeout)
                return self.jobs.pop(0) if name == "query-block-jobs" else r
        q = Busy(SOURCE_OK)
        m, r = self.mig(q)
        self.assertEqual(r["state"], "switched")
        n = q.names()
        self.assertEqual(q.sent[n.index("block-job-cancel")], ("block-job-cancel", {"device": "twinax-nd0", "force": True}))
        self.assertLess(n.index("block-job-cancel"), n.index("blockdev-mirror"))

    def assert_aborted(self, q, why):
        m, r = self.mig(q)
        self.assertEqual(r["state"], "failed")
        self.assertIn(why, r["reason"])
        n = q.names()
        self.assertIn("migrate_cancel", n)
        self.assertIn("block-job-cancel", n)                 # the source keeps running: jobs are cancelled, nothing is completed
        self.assertNotIn("block-job-complete", n[n.index("migrate_cancel"):])
        return n

    def test_abort_when_the_disk_mirror_cannot_start(self):
        self.assert_aborted(FakeQmp(fail={"blockdev-mirror": "no space"}), "no space")

    def test_abort_when_the_mirror_job_fails(self):
        self.assert_aborted(FakeQmp({"blockdev-mirror": [ev("BLOCK_JOB_COMPLETED", device="twinax-mig-nd0", error="io")]}), "copying the disk failed")

    def test_abort_when_the_memory_stream_fails(self):
        n = self.assert_aborted(FakeQmp({**SOURCE_OK, "migrate": [ev("MIGRATION", status="failed")]}), "memory copy failed")
        self.assertNotIn("migrate-continue", n)

    def test_the_memory_failure_carries_qemus_reason(self):
        m, r = self.mig(FakeQmp({**SOURCE_OK, "migrate": [ev("MIGRATION", status="failed")]},
                                reply={"query-migrate": {"error-desc": "Connection reset by peer"}}))
        self.assertEqual(r["reason"], "the memory copy failed: Connection reset by peer")

    def test_abort_when_the_final_switch_fails(self):
        m, r = self.mig(FakeQmp({**SOURCE_OK, "migrate-continue": [ev("MIGRATION", status="failed")]}))
        self.assertEqual((r["state"], r["reason"]), ("failed", "the final switch failed"))

    def test_nothing_arrives_in_time_is_a_lease_expiry(self):
        q = FakeQmp({"blockdev-mirror": []})                  # the mirror never gets ready
        orig = q.next_event
        q.next_event = lambda t: (self.now.__setitem__(0, self.now[0] + 400), orig(t))[1]
        m, r = self.mig(q)
        self.assertEqual(r["state"], "failed")
        self.assertIn("longer than allowed", r["reason"])
        self.assertIn("migrate_cancel", q.names())

    def test_a_copy_of_more_than_ten_minutes_goes_on_while_the_move_has_time(self):
        """Final audit A-02: each step ended after 600 s whatever the move was allowed, and the reason blamed the machines."""
        q = FakeQmp(SOURCE_OK)
        orig, calls = q.next_event, []

        def next_event(t):
            calls.append(1)
            if len(calls) <= 7:                                 # 700 s without a word before the disk copy is ready
                self.now[0] += 100
                return None
            return orig(t)
        q.next_event = next_event
        self.assertEqual(self.mig(q, lease_s=2400)[1]["state"], "switched")

    def test_master_gone_aborts_after_the_grace_time(self):
        q = FakeQmp({"blockdev-mirror": []})
        self.ok[0] = False
        orig = q.next_event
        q.next_event = lambda t: (self.now.__setitem__(0, self.now[0] + 20), orig(t))[1]
        m, r = self.mig(q)
        self.assertIn("server stopped answering", r["reason"])

    def test_cancel_is_the_entry_leaving_the_list(self):
        q = FakeQmp({"blockdev-mirror": []})
        e = {"id": "c" * 12, "lab": LAB, "node": 2, "role": "source", "disks": ["nd0"], "peer": "10.0.0.2", "port": 1, "nbd_port": 2, "peer_cn": "x"}
        m = migrate.Migrator(lambda l, n: self.tmp, self.tmp, lambda: True, lambda s: q, lambda: self.now[0], threaded=False)
        j = migrate.Job(e, 0.0)
        j.cancel.set()
        m._guard(j, m._source, DEV)
        self.assertEqual((j.state, j.reason), ("failed", "cancelled"))

    def test_a_withdrawn_switched_row_is_kept_to_be_read_but_never_holds_the_device_or_its_next_last_copy(self):
        """Review 6, item 1: the row of a switched move stays a minute after the master withdrew it (M-25); the agent never
        marks the device's NEXT stop as handed over (no last copy) from it."""
        m, row = self.mig(FakeQmp(SOURCE_OK))
        self.assertEqual(row["state"], "switched")
        m.apply([], [DEV])                                          # the master withdrew it
        self.assertEqual(m.report()[0]["state"], "switched")        # still readable...
        self.assertTrue(m.busy(LAB, 2))                             # its QEMU is the post-migrate one: no disk copy of it
                                                                    # (round 2, item 11) until the row goes
        import twinax_agent
        a = twinax_agent.Agent.__new__(twinax_agent.Agent)
        a.migrator, a.syncer = m, None
        a.launcher = type("L", (), {"skip_final": set(), "reconcile": lambda *x: None})()
        a.desired, a.desired_v = {"devices": [DEV], "wipe": [], "labs": [], "migrations": []}, 1
        a.send_report = lambda: None
        a.peers, a.run_probes, a.probes = (lambda: []), (lambda p: None), {}
        import threading
        a.probe_lock = threading.Lock()
        a.force_pull, a.want_v, a.want_h, a.labs_h = False, None, None, None
        a.sync()                                                    # one pass of the agent with the withdrawn row
        self.assertEqual(a.launcher.skip_final, set())
        m2, _ = self.mig(FakeQmp(SOURCE_OK))                        # while not withdrawn, the hand-over is still marked
        a.migrator, a.desired["migrations"] = m2, [dict(next(iter(m2.jobs.values())).e)]
        a.sync()
        self.assertEqual(a.launcher.skip_final, {(LAB[:8], 2)})

    def test_a_device_that_is_not_here_fails_with_a_reason(self):
        m = migrate.Migrator(lambda l, n: self.tmp, self.tmp, threaded=False)
        m.apply([{"id": "z" * 12, "lab": LAB, "node": 9, "role": "source"}], [DEV])
        self.assertEqual(m.report()[0]["reason"], "the device is not here")


class Target(Base):
    OK = {"migrate-incoming": [ev("MIGRATION", status="completed")]}

    def test_prepares_exports_and_receives(self):
        q = FakeQmp(self.OK)
        m, r = self.mig(q, "target")
        self.assertEqual(r["state"], "done")
        n = q.names()
        self.assertEqual([x for x in n if x in ("object-add", "nbd-server-start", "block-export-add", "migrate-incoming")],
                         ["object-add", "nbd-server-start", "block-export-add", "migrate-incoming"])
        args = dict(q.sent)
        self.assertEqual(args["nbd-server-start"]["addr"], {"type": "inet", "data": {"host": "10.0.0.2", "port": "49201"}})
        self.assertTrue(args["block-export-add"]["writable"])
        self.assertEqual(args["migrate-incoming"]["uri"], "tcp:10.0.0.2:49200")
        self.assertEqual(self.aborted, [])
        tail = n[n.index("migrate-incoming"):]                     # once it has the device: the export and the TLS object go, so a
        for c in ("block-export-del", "nbd-server-stop", "object-del"):   # later move away from here can inactivate the disk
            self.assertIn(c, tail)

    def test_the_target_takes_the_stream_and_disks_from_the_named_source_alone(self):
        """Audit 12-13, E2-08: any certificate of the CA, a removed member's too, could feed a move's target."""
        q = FakeQmp(self.OK)
        m, r = self.mig(q, "target", src_cn="member-a")
        self.assertEqual(r["state"], "done")
        sent = [(c, a) for c, a in q.sent]
        self.assertIn(("object-add", {"qom-type": "authz-simple", "id": "twinaxtls-a", "identity": "CN=member-a"}), sent)
        args = dict(sent)
        self.assertEqual(args["nbd-server-start"]["tls-authz"], "twinaxtls-a")
        self.assertIn(("migrate-set-parameters", {"tls-creds": "twinaxtls-s", "tls-authz": "twinaxtls-a"}), sent)
        self.assertIn(("object-del", {"id": "twinaxtls-a"}), sent)                    # gone with the move
        q2 = FakeQmp(self.OK)
        self.mig(q2, "target")                                                       # a master from before: the CA alone
        self.assertFalse([a for c, a in q2.sent if "tls-authz" in (a or {}) or (a or {}).get("qom-type") == "authz-simple"])

    def test_a_failed_stream_drops_the_half_device(self):
        m, r = self.mig(FakeQmp({"migrate-incoming": [ev("MIGRATION", status="failed")]}), "target")
        self.assertEqual(r["state"], "failed")
        self.assertEqual(self.aborted, [(LAB, 2)])
        self.assertEqual(r["reason"], "the machine did not receive the device")   # QEMU gave no reason: none invented

    def test_a_failed_load_carries_the_target_qemus_own_words(self):
        # QEMU prints a failed load to its log as it exits; query-migrate has no error-desc then (lane proof 12-07)
        os.makedirs(os.path.join(self.tmp, "w"))
        log = os.path.join(self.tmp, "w", "wrapper.txt")
        open(log, "w").write("qemu-system-x86_64: an old line from an earlier start\n")

        class Exits(FakeQmp):
            def cmd(self, name, args=None, timeout=10.0):
                if name == "migrate-incoming":
                    with open(log, "a") as f:
                        f.write("qemu-system-x86_64: Unknown savevm section or instance 'kvmclock' 0\n"
                                "qemu-system-x86_64: load of migration failed: Invalid argument\n")
                return super().cmd(name, args, timeout)
        m, r = self.mig(Exits({"migrate-incoming": [ev("MIGRATION", status="failed")]}), "target")
        self.assertEqual(r["reason"], "the machine did not receive the device: Unknown savevm section or instance 'kvmclock' 0; "
                                      "load of migration failed: Invalid argument")

    def test_an_agent_started_again_after_the_switch_never_touches_the_only_running_copy(self):
        """Duet A-602: the job began anew, migrate-incoming was refused, and the device's only copy was deleted."""
        for role, status, state in (("target", "running", "done"), ("target", "paused", "done"), ("source", "postmigrate", "switched")):
            q = FakeQmp(fail={"migrate-incoming": "The incoming migration has already been started", "blockdev-add": "in use"},
                        reply={"query-status": {"status": status}})
            m, r = self.mig(q, role)
            self.assertEqual((r["state"], r["pct"]), (state, 100), (role, status))
            self.assertEqual([n for n in q.names() if n in ("cont", "migrate-incoming", "blockdev-mirror", "migrate_cancel")], [])
            self.assertEqual(self.aborted, [])

    def test_an_agent_started_again_while_the_device_arrives_goes_on_receiving_it(self):
        q = FakeQmp({"query-migrate": [ev("MIGRATION", status="completed")]}, fail={"migrate-incoming": "already started"},
                    reply={"query-status": {"status": "inmigrate"}, "query-migrate": {"status": "active"}})
        m, r = self.mig(q, "target")
        self.assertEqual((r["state"], self.aborted), ("done", []))
        self.assertIn("nbd-server-stop", q.names())

    def test_one_that_fails_after_the_switch_is_no_failure(self):
        q = FakeQmp({"migrate-incoming": [ev("MIGRATION", status="failed")]}, reply={"query-status": {"status": "inmigrate"}})
        real = q.cmd
        def cmd(name, args=None, timeout=10.0):
            r = real(name, args, timeout)
            if name == "migrate-incoming":
                q.reply["query-status"] = {"status": "running"}
            return r
        q.cmd = cmd
        m, r = self.mig(q, "target")
        self.assertEqual((r["state"], self.aborted), ("done", []))

    def test_a_failed_stream_carries_qemus_reason(self):
        m, r = self.mig(FakeQmp({"migrate-incoming": [ev("MIGRATION", status="failed")]},
                                reply={"query-migrate": {"error-desc": "load of migration failed: Invalid argument"}}), "target")
        self.assertEqual(r["reason"], "the machine did not receive the device: load of migration failed: Invalid argument")

    def test_an_error_while_preparing_drops_the_half_device(self):
        m, r = self.mig(FakeQmp(fail={"nbd-server-start": "address in use"}), "target")
        self.assertIn("address in use", r["reason"])
        self.assertEqual(self.aborted, [(LAB, 2)])

    def test_master_gone_drops_the_half_device(self):
        q = FakeQmp()
        self.ok[0] = False
        orig = q.next_event
        q.next_event = lambda t: (self.now.__setitem__(0, self.now[0] + 20), orig(t))[1]
        m, r = self.mig(q, "target")
        self.assertEqual(self.aborted, [(LAB, 2)])
        self.assertEqual(r["state"], "failed")


class Creds(unittest.TestCase):
    def test_names_and_modes(self):
        src, dst = tempfile.mkdtemp(), os.path.join(tempfile.mkdtemp(), "t")
        for f in ("ca.pem", "cert.pem", "key.pem"):
            open(os.path.join(src, f), "w").write(f)
        migrate.make_creds(src, dst)
        self.assertEqual(sorted(os.listdir(dst)), ["ca-cert.pem", "client-cert.pem", "client-key.pem", "server-cert.pem", "server-key.pem"])
        self.assertEqual(oct(os.stat(os.path.join(dst, "server-key.pem")).st_mode & 0o777), "0o600")


if __name__ == "__main__":
    unittest.main()

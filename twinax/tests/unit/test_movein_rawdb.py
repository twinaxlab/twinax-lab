"""An old server's database read from its own files by a private server (movein/rawdb.py, 12-11): the version chosen from
the files, the copy without replication logs, a container with no network and the copy as its only data, and every
failure a sentence (the live proof reads the EVE disk on server-1)."""
import json, os, shutil, sys, tempfile, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "agent")]
from movein import rawdb
import movein_lock  # noqa: F401  (the machine-wide lock: a test's own)


class RawDb(unittest.TestCase):
    def setUp(self):
        # no spare asked of the machine's own /tmp (a busy tmpfs failed a check in the full suite 12-11); the room
        # checks set their own sizes inside
        for p in (patch.object(rawdb, "SPARE", 0), patch.object(rawdb, "IMAGE_ROOM", 0)):
            p.start()
            self.addCleanup(p.stop)

    def dir(self, files):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for rel, data in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
            with open(os.path.join(d, rel), "w") as f:
                f.write(data)
        return d

    def test_version_from_the_files(self):
        self.assertEqual(rawdb.version_of(self.dir({"mysql_upgrade_info": "8.0.46"})), ("mysql", "8.0.46"))
        self.assertEqual(rawdb.version_of(self.dir({"mysql_upgrade_info": "5.7.42\0"})), ("mysql", "5.7.42"))
        self.assertEqual(rawdb.version_of(self.dir({"mysql_upgrade_info": "10.3.39-MariaDB"})), ("mariadb", "10.3.39"))
        for files in ({}, {"mysql_upgrade_info": "garbage"}):
            with self.assertRaises(rawdb.RawDbError):
                rawdb.version_of(self.dir(files))

    def test_a_link_or_a_pipe_is_never_read_nor_quoted(self):
        """Review 12-11 item 5: a hostile disk's mysql_upgrade_info linked to a file of this machine was read and its
        first characters quoted into the report; a pipe there blocked for ever."""
        secret = self.dir({"token": "SECRET-TOKEN 8.0.1"})
        d = self.dir({})
        os.symlink(os.path.join(secret, "token"), os.path.join(d, "mysql_upgrade_info"))
        with self.assertRaises(rawdb.RawDbError) as e:
            rawdb.version_of(d)
        self.assertNotIn("SECRET", str(e.exception))
        p = self.dir({})
        os.mkfifo(os.path.join(p, "mysql_upgrade_info"))
        with self.assertRaisesRegex(rawdb.RawDbError, "not a plain file"):
            rawdb.version_of(p)
        with self.assertRaises(rawdb.RawDbError) as e:
            rawdb.version_of(self.dir({"mysql_upgrade_info": "SECRET-TOKEN"}))
        self.assertNotIn("SECRET", str(e.exception))

    def test_a_socket_in_the_data_folder_is_left_out(self):
        """Review 12-11 item 5: the RHEL family keeps mysql.sock in the data folder; copying it failed the whole read."""
        import socket
        src = self.dir({"ibdata1": "x"})
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        s.bind(os.path.join(src, "mysql.sock"))
        os.mkfifo(os.path.join(src, "pipe"))
        dest = os.path.join(self.dir({}), "copy")
        self.assertEqual(rawdb.copy_datadir(src, dest), 1)
        self.assertEqual(os.listdir(dest), ["ibdata1"])

    def test_clean_removes_what_a_cut_run_left(self):
        work = self.dir({f"{rawdb.NAME}/data/ibdata1": "hashes"})
        calls = []
        rawdb.clean(work, run=lambda argv: calls.append(argv) or (0, ""))
        self.assertFalse(os.path.exists(os.path.join(work, rawdb.NAME)))
        self.assertIn(["systemctl", "stop", rawdb.UNIT], calls)
        calls.clear()
        rawdb.clean(work, run=lambda argv: calls.append(argv) or (0, ""))
        self.assertEqual(calls, [])                                        # nothing left: nothing run

    def test_clean_never_stops_another_folders_server(self):
        """Review 12-11 round 3, item 1: another data folder's dump holds the lock: its unit and container stay."""
        import fcntl
        work = self.dir({f"{rawdb.NAME}/data/ibdata1": "hashes"})
        calls = []
        with open(rawdb.LOCK, "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            rawdb.clean(work, run=lambda argv: calls.append(argv) or (0, ""))
        self.assertFalse(os.path.exists(os.path.join(work, rawdb.NAME)))  # this folder's copy is still removed
        self.assertFalse([a for a in calls if a[0] == "systemctl" or "delete" in a])

    def test_exact_version_first_then_its_series(self):
        self.assertEqual(rawdb.images_for("mysql", "8.0.46"), ["mysql:8.0.46", "mysql:8.0"])

    def test_the_copy_leaves_replication_logs_out(self):
        src = self.dir({"ibdata1": "x" * 10, "eve_ng_db/users.ibd": "u", "binlog.000018": "b" * 100, "binlog.index": "i",
                        "mysql-bin.000001": "m", "auto.cnf": "a"})
        dest = os.path.join(self.dir({}), "copy")
        self.assertEqual(rawdb.copy_datadir(src, dest), 12)
        self.assertEqual(rawdb.size_of(src), 12)
        got = sorted(os.path.relpath(os.path.join(t, f), dest) for t, _, fs in os.walk(dest) for f in fs)
        self.assertEqual(got, ["auto.cnf", "eve_ng_db/users.ibd", "ibdata1"])

    def test_container_has_no_network_and_only_the_copy(self):
        s = rawdb.spec({"env": ["PATH=/usr/bin"]}, "/w/data", "/w/out", "eve_ng_db", "--skip-log-bin")
        net = [n for n in s["linux"]["namespaces"] if n["type"] == "network"]
        self.assertEqual(net, [{"type": "network"}])                      # a new, empty one: never a lab's
        binds = {m["destination"]: m["source"] for m in s["mounts"] if m["type"] == "bind"}
        self.assertEqual(binds, {"/var/lib/mysql": "/w/data", "/out": "/w/out"})
        self.assertEqual(s["process"]["args"][:2], ["/bin/sh", "-c"])
        self.assertEqual(s["process"]["args"][3:], ["sh", "eve_ng_db", "--skip-log-bin"])
        self.assertFalse(s["process"]["terminal"])
        self.assertIn("--skip-grant-tables --skip-networking", rawdb.SCRIPT)
        # live proof 12-11: the image's my.cnf (user=mysql) made the server refuse the root-owned copy
        self.assertIn("$D --no-defaults --user=root", rawdb.SCRIPT)
        json.dumps(s)

    def test_no_room_no_runtime_no_server_are_sentences(self):
        data = self.dir({"mysql_upgrade_info": "8.0.46", "ibdata1": "x"})
        work = self.dir({})
        with patch("ctr.runtime", return_value=("crun", None)):
            with self.assertRaisesRegex(rawdb.RawDbError, "no container runtime"):
                rawdb.dump(data, "eve_ng_db", work, work)
        with patch("ctr.runtime", return_value=("crun", "/usr/bin/crun")):
            with patch.object(rawdb, "SPARE", 1 << 62):
                with self.assertRaisesRegex(rawdb.RawDbError, "has not the room"):
                    rawdb.dump(data, "eve_ng_db", work, work)

            pulled = []

            class Store:
                def inspect(self, image):
                    return None

                def pull(self, image):
                    pulled.append(image)
                    raise RuntimeError("not found")
            with self.assertRaisesRegex(rawdb.RawDbError, r"no mysql 8\.0\.46 server could be had \(mysql:8\.0: not found\)"):
                rawdb.dump(data, "eve_ng_db", work, work, store=Store(), say=lambda _: None)
            # review 12-11 item 3: the image lands on the same disk; no room for it -> refused before any pull
            pulled.clear()
            with patch.object(rawdb, "IMAGE_ROOM", 1 << 62):
                with self.assertRaisesRegex(rawdb.RawDbError, "has not the room"):
                    rawdb.dump(data, "eve_ng_db", work, work, store=Store(), say=lambda _: None)
            self.assertEqual(pulled, [])

    def test_no_dump_says_the_servers_last_words_and_cleans_up(self):
        data = self.dir({"mysql_upgrade_info": "8.0.46", "ibdata1": "x"})
        work, ctr_root = self.dir({}), self.dir({"k/rootfs.tar": ""})
        calls = []

        def run(argv):
            calls.append(argv)
            if argv[0] == "systemd-run":                                  # the server ran and failed: its log is all
                with open(os.path.join(work, rawdb.NAME, "out", "server.log"), "w") as f:
                    f.write("[ERROR] Cannot downgrade from 80046 to 80045\n")
            return 0, ""

        class Store:
            def inspect(self, image):
                return {"Id": "x"}
        with patch("ctr.runtime", return_value=("crun", "/usr/bin/crun")), \
                patch("ctrimage.ensure", return_value={"key": "k", "env": []}), patch("ctr.unpack", return_value=None):
            with self.assertRaisesRegex(rawdb.RawDbError, "gave no dump of it: .*Cannot downgrade"):
                rawdb.dump(data, "eve_ng_db", work, ctr_root, store=Store(), run=run, say=lambda _: None)
        self.assertFalse(os.path.exists(os.path.join(work, rawdb.NAME)))      # the copy and the output are gone
        sr = next(c for c in calls if c[0] == "systemd-run")
        self.assertIn("--wait", sr)
        self.assertIn(f"MemoryMax={rawdb.MEMORY}", sr)

        # review 12-11 round 2, item 2: the container's root made its output a link to a file of this machine
        secret = self.dir({"key": "SECRET-KEY-LINE\n"})

        def linking(argv):
            if argv[0] == "systemd-run":
                out = os.path.join(work, rawdb.NAME, "out")
                os.symlink(os.path.join(secret, "key"), os.path.join(out, "dump.err"))
                os.symlink(os.path.join(secret, "key"), os.path.join(out, "dump.sql"))
            return 0, ""
        with patch("ctr.runtime", return_value=("crun", "/usr/bin/crun")), \
                patch("ctrimage.ensure", return_value={"key": "k", "env": []}), patch("ctr.unpack", return_value=None):
            with self.assertRaises(rawdb.RawDbError) as e:
                rawdb.dump(data, "eve_ng_db", work, ctr_root, store=Store(), run=linking, say=lambda _: None)
        self.assertNotIn("SECRET", str(e.exception))

    def test_one_server_at_a_time_on_the_machine(self):
        """Review 12-11 round 2, item 3: the unit and container names are the machine's; a second copy from another data
        folder stopped the first one's server mid-dump."""
        import fcntl
        data = self.dir({"mysql_upgrade_info": "8.0.46", "ibdata1": "x"})
        work = self.dir({})

        class Store:
            def inspect(self, image):
                return {"Id": "x"}
        with open(rawdb.LOCK, "a") as lk, patch("ctr.runtime", return_value=("crun", "/usr/bin/crun")), \
                patch("ctrimage.ensure", return_value={"key": "k", "env": []}):
            fcntl.flock(lk, fcntl.LOCK_EX)
            run = unittest.mock.Mock(return_value=(0, ""))
            with self.assertRaisesRegex(rawdb.RawDbError, "another move-in is reading an old database"):
                rawdb.dump(data, "eve_ng_db", work, work, store=Store(), run=run, say=lambda _: None)
            run.assert_not_called()                                       # nothing of the other run was stopped


if __name__ == "__main__":
    unittest.main()

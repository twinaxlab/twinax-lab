"""core._old_db / _old_accounts (EVE removal, part 4): whether the old platform's database is on this server decides
between carrying its accounts over and making the fresh install's account. Told from the database server's data folder
(the usual one or the one its configuration names), else from the running server's own list; never from an error's
wording. Offline: a temporary data folder, fake `which` and `run`."""
import os, shutil, subprocess, sys, tempfile, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
with patch("os.makedirs"):                      # core makes its folders under /opt at import
    import core


class OldDb(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="olddb-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.usual, self.named = os.path.join(self.dir, "usual"), os.path.join(self.dir, "named")
        os.makedirs(os.path.join(self.usual, "mysql"))
        os.makedirs(os.path.join(self.named, "mysql"))
        self.tools = {"my_print_defaults", "mysql"}     # what is installed
        self.defaults = f"--socket=/run/mysqld/mysqld.sock\n--datadir={self.named}\n--port=3306\n"
        self.listed = (0, "information_schema\nmysql\nperformance_schema\n", "")   # (code, out, err) of "show databases"
        self.query = (0, "", "")                                                    # ... of the accounts query
        self.calls = []
        for p in (patch.object(core, "MYSQL_DATA", self.usual), patch.object(core.shutil, "which", self.which),
                  patch.object(core.subprocess, "run", self.fake_run), patch.object(core, "db_cnf", lambda: "--defaults-extra-file=/x")):
            p.start()
            self.addCleanup(p.stop)

    def which(self, name):
        return "/usr/bin/" + name if name in self.tools else None

    def fake_run(self, argv, **kw):
        self.calls.append(argv)
        if argv[0] == "my_print_defaults":
            got = self.defaults
        elif argv[0] == "mysql" and "-e" in argv:
            got = self.listed
        elif argv[0] == "mysql":
            got = self.query
        else:
            raise AssertionError(argv)
        if isinstance(got, BaseException):
            raise got
        if isinstance(got, str):
            got = (0, got, "")
        return subprocess.CompletedProcess(argv, got[0], got[1], got[2])

    def asked_mysql(self):
        return [c for c in self.calls if c[0] == "mysql"]

    def test_present_in_the_usual_data_folder(self):
        os.makedirs(os.path.join(self.usual, "eve_ng_db"))
        self.tools = {"mysql"}                          # the client to read it with: the folder then tells it
        self.assertTrue(core._old_db())
        self.assertEqual(self.calls, [])

    def test_a_folder_left_without_its_client_is_no_database(self):
        """Full review 12-06, D5: the folder alone (EVE-NG removed, /var/lib/mysql/eve_ng_db left) made every backup fail
        on mysqldump and the accounts never ready. No client: no old database."""
        os.makedirs(os.path.join(self.usual, "eve_ng_db"))
        self.tools = set()
        self.assertFalse(core._old_db())
        self.assertIsNone(core._old_accounts())
        self.assertEqual(self.calls, [])

    def test_present_in_the_data_folder_the_configuration_names(self):
        os.makedirs(os.path.join(self.named, "eve_ng_db"))
        self.assertTrue(core._old_db())
        self.assertEqual(self.asked_mysql(), [])        # the folder told it: the server is not asked

    def test_present_only_in_the_running_servers_list(self):
        self.listed = (0, "information_schema\neve_ng_db\nmysql\n", "")
        self.assertTrue(core._old_db())
        self.assertEqual(self.asked_mysql()[0][:2], ["mysql", "--defaults-extra-file=/x"])   # the account file first

    def test_absent(self):
        self.assertFalse(core._old_db())
        self.listed = (0, "eve_ng_db_old\nmy_eve_ng_db\n", "")     # a name that only contains it is another database
        self.assertFalse(core._old_db())

    def test_a_file_of_that_name_is_not_the_database(self):
        open(os.path.join(self.usual, "eve_ng_db"), "w").close()
        self.assertFalse(core._old_db())

    def test_no_database_server_installed(self):
        self.tools = set()
        self.assertFalse(core._old_db())
        self.assertEqual(self.calls, [])

    def test_configuration_reader_missing_or_failing(self):
        os.makedirs(os.path.join(self.usual, "eve_ng_db"))
        self.tools = {"mysql"}
        self.assertTrue(core._old_db())
        self.tools = {"my_print_defaults", "mysql"}
        self.defaults = OSError("cannot run")
        self.assertTrue(core._old_db())
        shutil.rmtree(os.path.join(self.usual, "eve_ng_db"))
        self.defaults = subprocess.TimeoutExpired("my_print_defaults", 10)
        self.listed = (0, "eve_ng_db\n", "")
        self.assertTrue(core._old_db())                 # the server's list still tells it

    def test_server_access_denied(self):
        # A server whose account file is refused, with no eve_ng_db folder in any data folder this machine names: "not
        # here" (the made-up account is made, and gives way to an imported one while nobody has changed it). The text
        # of the error is never read, so a refusal that mentions eve_ng_db changes nothing.
        self.listed = (1, "", "ERROR 1045 (28000): Access denied for user 'eve-ng'@'localhost' (using password: YES) eve_ng_db\n")
        self.assertFalse(core._old_db())

    def test_server_not_running_or_hanging(self):
        self.listed = (1, "", "ERROR 2002 (HY000): Can't connect to local server through socket\n")
        self.assertFalse(core._old_db())
        self.listed = subprocess.TimeoutExpired("mysql", 20)
        self.assertFalse(core._old_db())
        self.listed = OSError("exec format error")
        self.assertFalse(core._old_db())

    # -------- _old_accounts: what is read once the database is there
    def test_no_database_no_rows(self):
        self.assertIsNone(core._old_accounts())
        self.assertEqual([c for c in self.asked_mysql() if "-e" not in c], [])

    def test_rows_are_read_with_null_as_none(self):
        os.makedirs(os.path.join(self.usual, "eve_ng_db"))
        self.query = (0, "admin\t$2y$hash\ta@x\tAdmin\t-1\t/\t1\tNULL\tNULL\tNULL\t0\t-1\tNULL\tadmin\n\n", "")
        rows = core._old_accounts()
        self.assertEqual(rows, [{"username": "admin", "password": "$2y$hash", "email": "a@x", "name": "Admin", "expiration": "-1",
                                 "folder": "/", "html5": "1", "cookie": None, "session": None, "ip": None, "pod": "0",
                                 "pexpiration": "-1", "lab": None, "role": "admin"}])
        q = self.asked_mysql()[-1]
        self.assertEqual((q[1], q[-1]), ("--defaults-extra-file=/x", "eve_ng_db"))

    def test_there_but_unreadable_is_a_failure_never_an_empty_list(self):
        os.makedirs(os.path.join(self.usual, "eve_ng_db"))
        self.query = (1, "", "ERROR 1045 (28000): Access denied\n")
        with self.assertRaises(core.Fail) as e:
            core._old_accounts()
        self.assertEqual(e.exception.code, 500)


if __name__ == "__main__":
    unittest.main()

"""Brief L6g (1, 2, 8): the bug-report bundle (agent/l6g_sysinfo: nothing secret or personal leaves), the desktop helper
packs (l6g_helpers: the Linux handler really runs against stand-in programs), the first-boot setup (l6g_firstboot, in a
temporary root with a fake command runner) and the outbound proxy (l6g_proxy)."""
import io, json, os, shutil, stat, subprocess, sys, tarfile, tempfile, time, types, unittest, unittest.mock, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import l6g_firstboot as fb
import l6g_helpers
import l6g_proxy
import l6g_sysinfo as si


def rd(p):
    with open(p) as f:
        return f.read()


class Bundle(unittest.TestCase):
    def test_nothing_secret_or_personal_is_left_and_stand_ins_are_stable(self):
        s = si.Scrubber(users=["alice", "bob"], hosts=["workstation", "server-1"])
        text = ("Dec 05 alice signed in from 192.168.1.20 (alice@example.org) on workstation\n"
                "password=hunter2 token: abcdef Authorization: Bearer xyz\n"
                "-----BEGIN PRIVATE KEY-----\nMIIEv\n-----END PRIVATE KEY-----\n"
                "proxy http://bob:s3cret@proxy.example:3128 mac 52:54:00:12:34:56 fe80::1 2001:db8::7\n"
                "cookie unetlab_session=0123456789abcdef0123456789abcdef /home/alice/labs\n"
                "again 192.168.1.20 and alice, at 12:34:56, 127.0.0.1, /usr/lib/python3/dist-packages/twinax_agent_module.py\n")
        out = s.text(text)
        for bad in ("alice", "bob", "workstation", "192.168.1.20", "hunter2", "abcdef", "xyz", "MIIEv", "s3cret", "52:54:00",
                    "2001:db8::7", "0123456789abcdef", "example.org"):
            self.assertNotIn(bad, out, bad)
        self.assertEqual(out.count("addr-1"), 2)                       # the same address, the same stand-in
        self.assertIn("12:34:56", out)                                 # a time is not an address
        self.assertIn("127.0.0.1", out)
        self.assertIn("/usr/lib/python3/dist-packages/twinax_agent_module.py", out)

    def test_objects_lose_addresses_names_and_secrets(self):
        s = si.Scrubber(hosts=["workstation"])
        got = s.obj({"addr": "10.0.0.2", "name": "workstation", "hostname": "workstation", "password": "x", "kvm": True, "ram_mb": 4096,
                     "notes": ["seen from 10.0.0.2"], "keys": 3})
        self.assertEqual(got, {"name": "host-1", "kvm": True, "ram_mb": 4096, "notes": ["seen from addr-1"], "keys": 3})

    def test_bundle_is_a_tar_gz_with_a_readme_and_scrubbed_entries(self):
        data = si.bundle({"system.txt": "kernel on workstation 10.1.2.3", "cluster.json": [{"addr": "1.2.3.4", "state": "healthy"}]},
                         si.Scrubber(hosts=["workstation"]), now=0)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            names = tf.getnames()
            sysf = tf.extractfile("twinax-report/system.txt").read().decode()
            clu = json.loads(tf.extractfile("twinax-report/cluster.json").read())
        self.assertEqual(names, ["twinax-report/README.txt", "twinax-report/system.txt", "twinax-report/cluster.json"])
        self.assertEqual(sysf, "kernel on host-1 addr-1")
        self.assertEqual(clu, [{"state": "healthy"}])

    def test_system_text_runs_here(self):
        t = si.system_text(run=lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="Filesystem\n", stderr=""))
        self.assertIn("kernel:", t)
        self.assertIn("processors:", t)

    def test_agent_route_master_only(self):
        self.assertEqual(si.route_for("twinax-master")({}, "member-x")[0], 403)


class HelperPacks(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = self.t.name
        self.addCleanup(self.t.cleanup)

    def test_packs_are_windows_and_linux_only_and_reproducible(self):
        w = zipfile.ZipFile(io.BytesIO(l6g_helpers.pack("windows")))
        self.assertEqual(sorted(w.namelist()), sorted(f"twinax-helper/{n}" for n in (
            "twinax-helper.ps1", "install.ps1", "uninstall.ps1", "install.cmd", "uninstall.cmd", "README.txt")))
        inst = w.read("twinax-helper/install.ps1").decode()
        for s in l6g_helpers.SCHEMES:
            self.assertIn(f'"{s}"', inst)
        self.assertIn("HKCU:", inst)
        self.assertNotIn("HKLM", inst)
        self.assertEqual(l6g_helpers.pack("linux"), l6g_helpers.pack("linux"))
        for other in ("macos", "osx", "darwin", ""):
            with self.assertRaises(ValueError):
                l6g_helpers.pack(other)

    def stubs(self, names):
        b = os.path.join(self.d, "bin")
        os.makedirs(b, exist_ok=True)
        for tool in ("sh", "sed", "grep", "dirname", "tr"):            # what the handler itself needs, nothing more
            os.symlink(shutil.which(tool), os.path.join(b, tool))
        for n in names:
            p = os.path.join(b, n)
            with open(p, "w") as f:
                f.write(f'#!/bin/sh\necho "{n} $*" >> "{self.d}/calls"\n')
            os.chmod(p, 0o755)
        return b

    def run_link(self, link, tools, server="10.0.0.1:8080", pin="QUJD"):
        z = zipfile.ZipFile(io.BytesIO(l6g_helpers.pack("linux", server, pin)))
        z.extractall(self.d)
        h = os.path.join(self.d, "twinax-helper", "twinax-helper")
        os.chmod(h, 0o755)
        b = self.stubs(tools) if not os.path.isdir(os.path.join(self.d, "bin")) else os.path.join(self.d, "bin")
        p = subprocess.run(["sh", h, link], env={"PATH": b, "HOME": self.d}, capture_output=True, text=True, timeout=20)
        time.sleep(0.2)                                                # the capture pipe runs in the background
        calls = rd(os.path.join(self.d, "calls")).splitlines() if os.path.exists(os.path.join(self.d, "calls")) else []
        return p.returncode, calls

    def test_linux_handler_starts_the_right_program_with_plain_arguments(self):
        tools = ["xterm", "telnet", "vncviewer", "xfreerdp", "remote-viewer", "wireshark", "curl", "notify-send"]
        cases = [("telnet://10.0.0.1:32769", "xterm -e telnet 10.0.0.1 32769"),
                 ("vnc://lab.example:5900", "vncviewer lab.example::5900"),
                 ("spice://10.0.0.1:5901", "remote-viewer spice://10.0.0.1:5901"),
                 ("rdp://full%20address=s:10.0.0.1:33000", "xfreerdp /v:10.0.0.1:33000 /cert:ignore /dynamic-resolution"),
                 ("capture://10.0.0.1:8080/abcdefghijklmnop1234?s=1",
                  "curl -s -N -k --pinnedpubkey sha256//QUJD https://10.0.0.1:8080/api/twinax/l6g/capture/stream?t=abcdefghijklmnop1234")]
        self.stubs(tools)
        for link, want in cases:
            rc, calls = self.run_link(link, tools)
            self.assertEqual(rc, 0, link)
            self.assertIn(want, calls, link)
        self.assertIn("wireshark -k -i -", calls)

    def test_xfce4_terminal_is_given_the_words_and_https_capture_needs_the_pin(self):
        """Audit 12-13, C2-21 (xfce4-terminal's -e takes one string) and C2-22 (curl -k read any server's certificate)."""
        self.stubs(["xfce4-terminal", "telnet", "wireshark", "curl", "notify-send"])
        rc, calls = self.run_link("telnet://10.0.0.1:32769", [])
        self.assertIn("xfce4-terminal -x telnet 10.0.0.1 32769", calls)
        rc, calls = self.run_link("capture://10.0.0.1:8080/abcdefghijklmnop1234?s=1", [], pin="")
        self.assertEqual(rc, 1)
        self.assertFalse([c for c in calls if c.startswith("curl")])
        rc, calls = self.run_link("capture://10.0.0.1:8080/abcdefghijklmnop1234", [], pin="")
        self.assertIn("curl -s -N http://10.0.0.1:8080/api/twinax/l6g/capture/stream?t=abcdefghijklmnop1234", calls)
        w = zipfile.ZipFile(io.BytesIO(l6g_helpers.pack("windows", "10.0.0.1", "QUJD"))).read("twinax-helper/twinax-helper.ps1").decode()
        self.assertIn("$Pin = 'QUJD'", w)
        self.assertIn("--pinnedpubkey sha256//$Pin", w)

    def test_the_capture_ends_with_wireshark_on_a_quiet_cable_too(self):
        """12-26, seen on Windows: curl notices a closed Wireshark only at its next packet, so the capture went on at the server."""
        b = self.stubs(["wireshark", "notify-send"])
        with open(os.path.join(b, "curl"), "w") as f:
            f.write(f'#!/bin/sh\necho $$ > "{self.d}/curl.pid"\nexec {shutil.which("sleep")} 30\n')
        os.chmod(os.path.join(b, "curl"), 0o755)
        for tls in ("", "?s=1"):
            rc, calls = self.run_link("capture://10.0.0.1:8080/abcdefghijklmnop1234" + tls, [])
            self.assertEqual((rc, calls[-1:]), (0, ["wireshark -k -i -"]))
            end, pid = time.time() + 5, os.path.join(self.d, "curl.pid")
            while not (os.path.exists(pid) and rd(pid).strip()) and time.time() < end:      # the pipe runs in the background
                time.sleep(0.02)
            got, pid = pid, int(rd(pid))
            os.unlink(got)
            while os.path.exists(f"/proc/{pid}") and time.time() < end:
                time.sleep(0.05)
            left = os.path.exists(f"/proc/{pid}")
            if left:
                os.kill(pid, 9)
            self.assertFalse(left, "curl still reads the capture after Wireshark closed")
        w = l6g_helpers.WIN_HELPER                                      # (seen on Windows 11 itself, 12-26)
        self.assertLess(w.index("Wait-Process"), w.index("taskkill.exe"))

    def test_the_pin_is_the_certificates_public_key_as_curl_reads_it(self):
        key, cert = os.path.join(self.d, "k.pem"), os.path.join(self.d, "c.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", key,
                        "-out", cert, "-subj", "/CN=t", "-days", "1"], check=True, capture_output=True)
        want = subprocess.run(f"openssl x509 -in {cert} -pubkey -noout | openssl pkey -pubin -outform der | openssl dgst -sha256 -binary | base64",
                              shell=True, check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(l6g_helpers.pin_of(cert), want)
        self.assertEqual(l6g_helpers.pin_of(os.path.join(self.d, "none.pem")), "")
        with self.assertRaises(ValueError):
            l6g_helpers.pack("linux", "10.0.0.1", "a'b")

    def test_a_crafted_link_runs_nothing(self):
        tools = ["xterm", "telnet", "vncviewer", "notify-send"]
        self.stubs(tools)
        for link in ("telnet://x;touch /tmp/pwn:23", "telnet://$(id):23", "vnc://a:99999", "telnet://a:23 -e sh",
                     "capture://a/short", "http://x", "telnet://a:23/../../x"):
            rc, calls = self.run_link(link, tools)
            self.assertEqual(rc, 1, link)
            self.assertTrue(all(c.startswith("notify-send") for c in calls), (link, calls))

    def test_a_refused_link_is_said_on_the_terminal_even_where_no_notification_shows(self):
        """Lane proof 12-07: a machine with notify-send but no notification service lost the helper's sentence."""
        b = self.stubs(["xterm", "telnet"])
        with open(os.path.join(b, "notify-send"), "w") as f:
            f.write("#!/bin/sh\necho 'GDBus.Error: The name is not activatable' >&2\nexit 1\n")
        os.chmod(os.path.join(b, "notify-send"), 0o755)
        z = zipfile.ZipFile(io.BytesIO(l6g_helpers.pack("linux", "10.0.0.1:8080")))
        z.extractall(self.d)
        p = subprocess.run(["sh", os.path.join(self.d, "twinax-helper", "twinax-helper"), "telnet://-oProxyCommand=x:23"],
                           env={"PATH": b, "HOME": self.d}, capture_output=True, text=True, timeout=20)
        self.assertEqual(p.returncode, 1)
        self.assertIn("Not a valid telnet link", p.stderr)
        self.assertNotIn("GDBus", p.stderr)

    def test_linux_install_registers_every_scheme_for_the_user(self):
        z = zipfile.ZipFile(io.BytesIO(l6g_helpers.pack("linux")))
        self.assertEqual(stat.S_IMODE(z.getinfo("twinax-helper/install.sh").external_attr >> 16), 0o755)
        desk = z.read("twinax-helper/twinax-helper.desktop").decode()
        for s in l6g_helpers.SCHEMES:
            self.assertIn(f"x-scheme-handler/{s};", desk)
        self.assertIn("for s in telnet vnc spice rdp capture;", z.read("twinax-helper/install.sh").decode())


class FirstBoot(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.r = self.t.name
        self.addCleanup(self.t.cleanup)
        self.calls = []
        for n, wifi, carrier in (("enp3s0", False, "1"), ("enp4s0", False, "0"), ("wlp2s0", True, "0"), ("lo", False, "1")):
            d = os.path.join(self.r, "sys/class/net", n)
            os.makedirs(d)
            if n != "lo":
                os.makedirs(os.path.join(d, "device"))
            if wifi:
                os.makedirs(os.path.join(d, "wireless"))
            with open(os.path.join(d, "carrier"), "w") as f:
                f.write(carrier)

    def run_(self, cmd, **kw):
        self.calls.append(cmd)
        out = "[]" if cmd[:2] == ["ip", "-j"] else ""
        return types.SimpleNamespace(returncode=0 if cmd[0] != "systemctl" or cmd[1] != "is-enabled" else 1, stdout=out, stderr="")

    def write(self, path, text=""):
        p = os.path.join(self.r, path.lstrip("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def test_any_existing_setup_means_hands_off(self):
        which = lambda n: "/bin/" + n
        self.assertEqual(fb.configured(self.r, self.run_, which), (False, ""))
        for path, by in (("etc/netplan/01-netcfg.yaml", "netplan"), ("etc/NetworkManager/system-connections/Wired.nmconnection", "NetworkManager"),
                         ("etc/systemd/network/10-x.network", "systemd-networkd"), ("etc/sysconfig/network-scripts/ifcfg-eth0", "ifcfg")):
            with tempfile.TemporaryDirectory() as r:
                p = os.path.join(r, path)
                os.makedirs(os.path.dirname(p))
                open(p, "w").close()
                self.assertEqual(fb.configured(r, self.run_, which), (True, by))
        self.write("etc/network/interfaces", "auto lo\niface lo inet loopback\n")
        self.assertFalse(fb.configured(self.r, self.run_, which)[0])
        self.write("etc/network/interfaces", "auto lo\niface lo inet loopback\nauto eth0\niface eth0 inet dhcp\n")
        self.assertEqual(fb.configured(self.r, self.run_, which), (True, "ifupdown"))

    def test_a_default_route_means_set_up(self):
        run = lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout='[{"dst":"default","gateway":"10.0.0.1"}]', stderr="")
        self.assertEqual(fb.configured(self.r, run, lambda n: "/bin/" + n), (True, "a default route"))

    def test_proposal_is_dhcp_on_wired_cards_with_a_cable(self):
        self.assertEqual(fb.defaults(self.r, "box")["cards"], {"enp3s0": {"mode": "dhcp"}})
        with open(os.path.join(self.r, "sys/class/net/enp3s0/carrier"), "w") as f:
            f.write("0")
        self.assertEqual(sorted(fb.defaults(self.r, "box")["cards"]), ["enp3s0", "enp4s0"])     # no cable anywhere: every wired card

    def test_settings_are_checked(self):
        ok = fb.check({"hostname": "lab-1", "cards": {"enp3s0": {"mode": "static", "address": "192.168.1.10/24", "gateway": "192.168.1.1"}},
                       "dns": ["1.1.1.1"], "ntp": ["pool.ntp.org"]})
        self.assertEqual(ok["cards"]["enp3s0"]["address"], "192.168.1.10/24")
        for bad in ({"hostname": "bad_name"}, {"cards": {"enp3s0": {"mode": "static", "address": "192.168.1.10"}}},
                    {"cards": {"enp3s0": {"mode": "static", "address": "192.168.1.10/24", "gateway": "10.0.0.1"}}},
                    {"cards": {"x; rm": {"mode": "dhcp"}}}, {"dns": ["dns.example"]}, {"ntp": ["a b"]}, {"proxy": "ftp://x"}):
            with self.assertRaises(fb.Bad, msg=str(bad)):
                fb.check(bad)

    def test_netplan_write_and_undo(self):
        which = lambda n: "/bin/" + n if n == "netplan" else None
        did = fb.apply({"hostname": "", "cards": {"enp3s0": {"mode": "static", "address": "10.1.1.5/24", "gateway": "10.1.1.1"}},
                        "dns": ["10.1.1.1"]}, self.r, self.run_, which, say=lambda s: None)
        self.assertIn("network through netplan", did[0])
        y = rd(os.path.join(self.r, "etc/netplan/60-twinax.yaml"))
        self.assertIn("addresses: [10.1.1.5/24]", y)
        self.assertIn("via: 10.1.1.1", y)
        self.assertIn(["netplan", "apply"], self.calls)
        fb.undo(self.r, self.run_)
        self.assertFalse(os.path.exists(os.path.join(self.r, "etc/netplan/60-twinax.yaml")))

    def test_settings_written_and_not_applied_are_not_done(self):
        """Audit 12-08, M78: the machine's network tool refused the settings; the setup was marked done all the same and
        every later install skipped it."""
        which = lambda n: "/bin/" + n if n == "netplan" else None
        refuses = lambda cmd, **k: __import__("types").SimpleNamespace(returncode=1 if cmd[:2] == ["netplan", "apply"] else 0, stdout="", stderr="Invalid YAML")
        with self.assertRaises(fb.Bad) as c:
            fb.apply({"hostname": "", "cards": {"enp3s0": {"mode": "dhcp"}}}, self.r, refuses, which, say=lambda s: None)
        self.assertIn("written and not applied (netplan apply", str(c.exception))
        self.assertFalse(os.path.exists(fb._done_mark(self.r)))
        self.assertTrue(os.path.exists(os.path.join(self.r, "etc/netplan/60-twinax.yaml")))      # there, with its undo recorded
        fb.undo(self.r, self.run_)
        self.assertFalse(os.path.exists(os.path.join(self.r, "etc/netplan/60-twinax.yaml")))

    def test_a_setup_that_failed_is_tried_again_first_never_taken_for_the_machines_own(self):
        """Codex part 3, E16: after the failed apply, the next run found its own netplan file, called the network "set
        up", and skipped the setup for good; the machine could stay unreachable."""
        which = lambda n: "/bin/" + n if n == "netplan" else None
        bad = lambda cmd, **k: __import__("types").SimpleNamespace(returncode=1 if cmd[:2] == ["netplan", "apply"] else 0, stdout="", stderr="no")
        good = lambda cmd, **k: __import__("types").SimpleNamespace(returncode=0, stdout="", stderr="")
        with self.assertRaises(fb.Bad):
            fb.apply({"hostname": "", "cards": {"enp3s0": {"mode": "dhcp"}}}, self.r, bad, which, say=lambda s: None)
        self.assertTrue(os.path.exists(fb._pending(self.r)))
        with unittest.mock.patch("builtins.print"):
            self.assertEqual(fb.main(["--if-needed", "--first-install"], self.r, run=bad, which=which), 1)      # a cut install run again
            self.assertFalse(os.path.exists(fb._done_mark(self.r)))
            self.assertEqual(fb.main([], self.r, run=good, which=which), 0)                    # and by hand
        self.assertTrue(os.path.exists(fb._done_mark(self.r)))
        self.assertFalse(os.path.exists(fb._pending(self.r)))
        fb.undo(self.r, self.run_)                                                        # the record is the first run's:
        self.assertFalse(os.path.exists(os.path.join(self.r, "etc/netplan/60-twinax.yaml")))   # the file goes, not "restored"

    def test_a_first_install_run_again_leaves_a_network_that_works_by_now(self):
        """The settings that could not be applied went over the address typed since."""
        which = lambda n: "/bin/" + n if n == "netplan" else None
        bad = lambda cmd, **k: __import__("types").SimpleNamespace(returncode=1 if cmd[:2] == ["netplan", "apply"] else 0, stdout="", stderr="no")
        with self.assertRaises(fb.Bad):
            fb.apply({"hostname": "", "cards": {"enp3s0": {"mode": "dhcp"}}}, self.r, bad, which, say=lambda s: None)
        # by a route, or (a network of its own, no gateway) by an address only
        only = lambda cmd, **k: __import__("types").SimpleNamespace(returncode=0, stderr="", stdout='[{"ifname": "enp3s0", "addr_info": [{"local": "203.0.113.9"}]}]' if "addr" in cmd else "[]")
        for route, run, has in (("enp3s0\t00000000\t010200C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n", self.run_, which), ("", only, lambda n: "/bin/" + n if n in ("netplan", "ip") else None)):
            self.write("proc/net/route", "Iface\tDestination\n" + route)
            ran, out = [], io.StringIO()
            with unittest.mock.patch("sys.stdout", out):
                self.assertEqual(fb.main(["--if-needed", "--first-install"], self.r, lambda cmd, **k: (ran.append(cmd[:2]), run(cmd, **k))[1], has), 0)
            self.assertNotIn(["netplan", "apply"], ran)
            self.assertIn("were never applied", out.getvalue())
            self.assertTrue(os.path.exists(fb._pending(self.r)))                         # kept for a run by hand
            os.unlink(fb._done_mark(self.r))
        for f, up, down in (("route", "enp3s0\t00000000\t010200C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n", "enp3s0\t000200C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0\n"),
                            ("ipv6_route", f"{'0' * 32} 00 {'0' * 32} 00 {'f' * 32} 00000400 00000001 00000000 00000003 enp3s0\n",
                             f"{'0' * 32} 00 {'0' * 32} 00 {'0' * 32} ffffffff 00000001 00000000 00200200 lo\n")):
            self.write("proc/net/" + f, down)
            self.assertFalse(fb._routed(self.r), f)
            self.write("proc/net/" + f, up)
            self.assertTrue(fb._routed(self.r), f)
            self.write("proc/net/" + f, down)

    def test_undo_gives_back_the_machine_name_and_takes_the_proxy_off(self):
        """Codex part 3, E18: both changes bypassed the undo record: an undo was filed as done with the new name and the
        proxy still in force."""
        ran = []
        run = lambda cmd, **k: (ran.append(cmd), __import__("types").SimpleNamespace(returncode=0, stdout="", stderr=""))[1]
        j = fb.Journal(self.r)
        j.hostname, j.proxy = "old-name", True
        j.save()
        taken = []
        with unittest.mock.patch("l6g_proxy.apply", lambda url, root=None, run=None, **k: taken.append(url) or ["proxy removed"]):
            did = fb.undo(self.r, run)
        self.assertIn(["hostnamectl", "set-hostname", "old-name"], ran)
        self.assertEqual(taken, [""])
        self.assertIn("the proxy taken off", did)
        j = fb.Journal(self.r)                                               # a name that could not be given back: the
        j.hostname = "old-name"                                              # record stays for another undo
        j.save()
        bad = lambda cmd, **k: __import__("types").SimpleNamespace(returncode=1, stdout="", stderr="denied")
        self.assertTrue(any("NOT put back" in x for x in fb.undo(self.r, bad)))
        self.assertTrue(os.path.exists(os.path.join(self.r, fb.STATE.lstrip("/"), "firstboot", "undo.json")))

    def test_settings_undone_or_that_no_tool_can_take_are_not_tried_again(self):
        """Final audit E-01, E-13: they stayed "pending", and every later install wrote them again, or failed on them."""
        with tempfile.TemporaryDirectory() as r:
            with self.assertRaises(fb.Bad):
                fb.apply({"cards": {"eth0": {"mode": "dhcp"}}}, r, self.run_, lambda n: None, say=lambda s: None)
            self.assertFalse(os.path.exists(fb._pending(r)))
            bad = lambda cmd, **k: __import__("types").SimpleNamespace(returncode=1, stdout="", stderr="no")
            with self.assertRaises(fb.Bad):
                fb.apply({"cards": {"eth0": {"mode": "dhcp"}}}, r, bad, lambda n: "/sbin/ifup" if n == "ifup" else None, say=lambda s: None)
            self.assertTrue(os.path.exists(fb._pending(r)))
            fb.undo(r, self.run_)
            self.assertFalse(os.path.exists(fb._pending(r)))

    def test_networkd_ifupdown_and_networkmanager(self):
        os.makedirs(os.path.join(self.r, "usr/lib/systemd"))
        open(os.path.join(self.r, "usr/lib/systemd/systemd-networkd"), "w").close()
        fb.apply({"cards": {"enp3s0": {"mode": "dhcp"}}}, self.r, self.run_, lambda n: None, say=lambda s: None)
        self.assertIn("DHCP=yes", rd(os.path.join(self.r, "etc/systemd/network/20-twinax-enp3s0.network")))
        with tempfile.TemporaryDirectory() as r:
            fb.apply({"cards": {"eth0": {"mode": "dhcp"}}}, r, self.run_, lambda n: "/sbin/ifup" if n == "ifup" else None, say=lambda s: None)
            self.assertIn("iface eth0 inet dhcp", rd(os.path.join(r, "etc/network/interfaces.d/twinax")))
            self.assertIn("source /etc/network/interfaces.d/*", rd(os.path.join(r, "etc/network/interfaces")))
            fb.undo(r, self.run_)
            self.assertFalse(os.path.exists(os.path.join(r, "etc/network/interfaces")))
        self.calls.clear()
        nm_run = lambda cmd, **kw: (self.calls.append(cmd), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1]
        with tempfile.TemporaryDirectory() as r:
            fb.apply({"cards": {"eno1": {"mode": "dhcp"}}, "dns": ["9.9.9.9"]}, r, nm_run, lambda n: "/bin/nmcli" if n == "nmcli" else None,
                     say=lambda s: None)
            add = next(c for c in self.calls if c[:3] == ["nmcli", "connection", "add"])
            self.assertEqual(add[add.index("ipv4.dns") + 1], "9.9.9.9")
            fb.undo(r, nm_run)
            self.assertIn(["nmcli", "connection", "delete", "twinax-eno1"], self.calls)
        self.calls.clear()                                                   # Codex part 3, E17: IPv6 goes to IPv6 settings
        with tempfile.TemporaryDirectory() as r:
            fb.apply({"cards": {"eno1": {"mode": "static", "address": "2001:db8::5/64", "gateway": "2001:db8::1"}},
                      "dns": ["2001:4860:4860::8888", "9.9.9.9"]}, r, nm_run, lambda n: "/bin/nmcli" if n == "nmcli" else None,
                     say=lambda s: None)
            add = next(c for c in self.calls if c[:3] == ["nmcli", "connection", "add"])
            self.assertEqual(add[add.index("ipv6.addresses") + 1], "2001:db8::5/64")
            self.assertEqual(add[add.index("ipv6.gateway") + 1], "2001:db8::1")
            self.assertEqual((add[add.index("ipv6.dns") + 1], "ipv4.dns" in add), ("2001:4860:4860::8888", False))   # nmcli refuses it on a card
            self.calls.clear()                                               # with IPv4 off (tried 12-26); and a second run
            fb.apply({"cards": {"eno1": {"mode": "dhcp"}}}, r, nm_run, lambda n: "/bin/nmcli" if n == "nmcli" else None, say=lambda s: None,
                     journal=fb.Journal.load(r))                             # never leaves two connections of one name
            self.assertIn("nmcli connection delete", " ".join(next(c for c in self.calls if "nmcli" in " ".join(c) and "connection" in " ".join(c))))
            self.assertNotIn("ipv4.addresses", add)
        j = fb.Journal(self.r)
        fb._ifupdown({"cards": {"eth0": {"mode": "static", "address": "2001:db8::5/64"}}, "dns": []}, j)
        self.assertIn("iface eth0 inet6 static", open(os.path.join(self.r, "etc/network/interfaces.d/twinax")).read())

    def test_a_network_set_by_hand_after_a_failed_setup_is_never_replaced(self):
        """Duet E-305: the first setup failed (cable out) and stayed pending; the admin set a fixed address by hand, and the
        next update applied the old settings over it, or deleted the setup's own connection he had typed it into (V-32)."""
        nm = lambda n: "/bin/nmcli" if n == "nmcli" else None
        def fails(cmd, **kw):
            up_ = "nmcli" in cmd and "up" in cmd
            return types.SimpleNamespace(returncode=4 if up_ else 0, stdout="", stderr="no carrier" if up_ else "")
        for by_hand in ("etc/NetworkManager/system-connections/office.nmconnection", "proc/net/route", None):
            with tempfile.TemporaryDirectory() as r, unittest.mock.patch("sys.stdout", io.StringIO()):
                with self.assertRaises(fb.Bad):
                    fb.apply({"cards": {"eno1": {"mode": "dhcp"}}}, r, fails, nm, say=lambda s: None)
                mine = os.path.join(r, "etc/NetworkManager/system-connections/twinax-eno1.nmconnection")
                os.makedirs(os.path.dirname(mine), exist_ok=True)
                open(mine, "w").close()                          # what the failed run itself left is not the admin's
                if by_hand:
                    os.makedirs(os.path.dirname(os.path.join(r, by_hand)), exist_ok=True)
                    with open(os.path.join(r, by_hand), "w") as f:
                        f.write("Iface\tDestination\tGateway\neno1\t00000000\t0101A8C0\t0003\n")
                ran = []
                run = lambda cmd, **kw: (ran.append(" ".join(cmd)), types.SimpleNamespace(returncode=0, stdout="", stderr=""))[1]
                self.assertEqual(fb.main(["--if-needed"], r, run, nm), 0)
                self.assertEqual(ran, [], by_hand)
                self.assertIn("never applied", sys.stdout.getvalue())
                sys.stdout.truncate(0)
                self.assertEqual(fb.main(["--if-needed"], r, run, nm), 0)
                self.assertNotIn("never applied", sys.stdout.getvalue())                   # said once
                self.assertEqual(ran, [], by_hand)
                self.assertEqual(fb.main([], r, run, nm), 0)                               # by hand: the settings are still there
                self.assertTrue(any("connection up" in c for c in ran))
                self.assertFalse(os.path.exists(fb._pending(r)))

    def test_ntp_through_timesyncd_or_chrony(self):
        self.write("usr/lib/systemd/system/systemd-timesyncd.service")
        j = fb.Journal(self.r)
        self.assertEqual(fb._ntp(["ntp.example"], j, self.r, None), [["systemctl", "restart", "systemd-timesyncd"]])
        self.assertIn("NTP=ntp.example", rd(os.path.join(self.r, "etc/systemd/timesyncd.conf.d/twinax.conf")))
        with tempfile.TemporaryDirectory() as r:
            p = os.path.join(r, "etc/chrony.conf")
            os.makedirs(os.path.dirname(p))
            with open(p, "w") as f:
                f.write("pool 2.fedora.pool.ntp.org iburst\n")
            j = fb.Journal(r)
            fb._ntp(["a.example"], j, r, None)
            fb._ntp(["b.example"], j, r, None)                         # twice: one block, the newest
            text = open(p).read()
            self.assertEqual(text.count("# twinax ntp"), 1)
            self.assertIn("server b.example iburst", text)
            self.assertNotIn("a.example", text)
            self.assertEqual(j.changed["/etc/chrony.conf"], "pool 2.fedora.pool.ntp.org iburst\n")

    def test_main_on_a_set_up_machine_changes_nothing(self):
        self.write("etc/netplan/00-installer-config.yaml", "network: {}\n")
        state = os.path.join(self.r, fb.STATE.lstrip("/"))
        walk = lambda: sorted(os.path.join(d, f) for d, _, fs in os.walk(self.r) for f in fs if not d.startswith(state))
        before = walk()
        out = io.StringIO()
        with unittest.mock.patch("sys.stdout", out):
            self.assertEqual(fb.main(["--if-needed", "--first-install"], self.r), 0)
        self.assertIn("left as it is", out.getvalue())
        self.assertEqual(walk(), before)                                       # only its done mark, under its state
        self.assertEqual(os.listdir(os.path.join(state, "firstboot")), ["done"])

    def test_questions_are_prefilled(self):
        answers = iter(["", "", "fixed", "10.0.0.9/24", "10.0.0.1", "", "", "", "", ""])
        with unittest.mock.patch.object(fb, "cards", lambda root=None: [{"name": "enp3s0"}, {"name": "enp4s0"}]):
            s = fb.ask({"hostname": "box", "cards": {"enp3s0": {"mode": "dhcp"}}}, inp=lambda p: next(answers), out=lambda s: None)
        self.assertEqual(s["hostname"], "box")
        self.assertEqual(s["cards"], {"enp3s0": {"mode": "dhcp"}, "enp4s0": {"mode": "static", "address": "10.0.0.9/24", "gateway": "10.0.0.1"}})


class Proxy(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.r = self.t.name
        self.addCleanup(self.t.cleanup)
        for d in ("etc/apt/apt.conf.d", "etc/dnf"):
            os.makedirs(os.path.join(self.r, d))
        with open(os.path.join(self.r, "etc/dnf/dnf.conf"), "w") as f:
            f.write("[main]\ngpgcheck=True\n")
        with open(os.path.join(self.r, "etc/environment"), "w") as f:
            f.write('PATH="/usr/bin"\n')
        self.env = {}

    def test_set_then_remove_touches_only_twinax_blocks(self):
        run = lambda *a, **k: None
        did = l6g_proxy.apply("http://u:pw@proxy.example:3128", "localhost,10.0.0.0/8", self.r, run, self.env)
        self.assertTrue(any("apt" in d for d in did))
        self.assertEqual(self.env["https_proxy"], "http://u:pw@proxy.example:3128")
        self.assertEqual(self.env["no_proxy"], "localhost,10.0.0.0/8,127.0.0.1,::1")   # this server always direct (P-30)
        unit = os.path.join(self.r, "etc/systemd/system/twinax-agent.service.d/twinax-proxy.conf")
        self.assertEqual(stat.S_IMODE(os.stat(unit).st_mode), 0o600)
        self.assertNotIn("pw", rd(os.path.join(self.r, "etc/dnf/dnf.conf")))         # world-readable: never the password (L6g2)
        pub = l6g_proxy.public(self.r)
        self.assertEqual(pub, {"url": "http://proxy.example:3128", "user": "u", "has_password": True, "no_proxy": "localhost,10.0.0.0/8,127.0.0.1,::1"})
        l6g_proxy.apply("", None, self.r, run, self.env)
        self.assertEqual(rd(os.path.join(self.r, "etc/dnf/dnf.conf")), "[main]\ngpgcheck=True\n")
        self.assertEqual(rd(os.path.join(self.r, "etc/environment")), 'PATH="/usr/bin"\n')
        self.assertFalse(os.path.exists(unit))
        self.assertFalse(os.path.exists(os.path.join(self.r, "etc/apt/apt.conf.d/90twinax-proxy")))
        self.assertNotIn("https_proxy", self.env)

    def test_bad_proxies_are_refused(self):
        # audit 12-13, E1b-05: # and ? end a URL's address part: the account was cut there
        for bad in ("proxy.example:3128", "http://proxy.example", "socks5://p:1080", "http://p:99999", "http://p:80\nx=1",
                    "http://u:p#w@p:3128", "http://u?x:pw@p:3128"):
            with self.assertRaises(l6g_proxy.Bad, msg=bad):
                l6g_proxy.check(bad)
        self.assertEqual(l6g_proxy.check("https://[2001:db8::1]:8080/"), ("https://[2001:db8::1]:8080", "localhost,127.0.0.1,::1"))

    def test_a_machine_that_never_had_a_proxy_keeps_its_files_untouched(self):
        """The server's removal takes the proxy out: with none set it wrote /etc/environment and dnf.conf again all the same."""
        kept = {}
        for name, text in (("etc/environment", "A=1\n\n"), ("etc/dnf/dnf.conf", "[main]\ngpgcheck=1")):
            p = os.path.join(self.r, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
            kept[p] = (text, os.stat(p).st_ino)
        l6g_proxy.apply("", None, self.r, lambda *a, **k: None, {})
        for p, (text, ino) in kept.items():
            with open(p) as f:
                self.assertEqual((f.read(), os.stat(p).st_ino), (text, ino), p)

    def test_a_saved_proxy_the_rule_refuses_is_never_given_out(self):
        """Audit 12-13, E1b-05: get() returned the file as it was; one saved under the older rule went into the units."""
        f = l6g_proxy._file(self.r)
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "w") as fh:
            json.dump({"url": "http://u:p#w@p:3128", "no_proxy": ""}, fh)
        self.assertEqual(l6g_proxy.get(self.r)["url"], "")

    def test_this_server_is_always_reached_without_the_proxy(self):
        """Second pass P-30: a no-proxy list typed without the loopback sent the service's own health checks to the
        proxy, and the watchdog restarted a healthy service; the checks themselves never use a proxy either."""
        self.assertEqual(l6g_proxy.check("http://p:3128", "intra.example"), ("http://p:3128", "intra.example,localhost,127.0.0.1,::1"))
        self.assertEqual(l6g_proxy.check("http://p:3128", "127.0.0.1,x")[1], "127.0.0.1,x,localhost,::1")
        import l6g_update, watchdog, urllib.request
        for opener in (l6g_update.DIRECT.__self__, watchdog.DIRECT):
            self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in opener.handlers))
        with unittest.mock.patch.dict(os.environ, {"http_proxy": "http://p:3128"}):
            o = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in o.handlers))



if __name__ == "__main__":
    unittest.main()

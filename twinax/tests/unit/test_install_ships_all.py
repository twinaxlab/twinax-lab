"""DEC-A item 2 (12-06): install.sh shipped only the service's top-level modules; the packages the EVE removal added
(eveapi/, webfront/, labyaml/, movein/) and the device definitions (devices/*.yaml, read by devdefs.py) were never
installed, so an installed master would fail at its first import of one. Every package the service imports and every
data folder or file it reads beside its code must be shipped by install.sh."""
import ast, os, re, unittest

EVE = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
INSTALL = open(os.path.join(EVE, "install.sh"), encoding="utf-8").read()
NOT_SERVICE = {"tests", "app", "agent", "native", "__pycache__"}     # the agent ships its own way (install.sh line for agent/)


def packages():
    return sorted(d for d in os.listdir(EVE) if d not in NOT_SERVICE and os.path.isfile(os.path.join(EVE, d, "__init__.py")))


def imported_locals():
    """Top-level names the service's code imports that are folders of this tree (packages), from every shipped module."""
    files = [os.path.join(EVE, f) for f in os.listdir(EVE) if f.endswith(".py")]
    for p in packages():
        files += [os.path.join(EVE, p, f) for f in os.listdir(os.path.join(EVE, p)) if f.endswith(".py")]
    got = set()
    for f in files:
        tree = ast.parse(open(f, encoding="utf-8").read(), f)
        for n in ast.walk(tree):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else \
                [n.module] if isinstance(n, ast.ImportFrom) and n.module and not n.level else []
            for m in names:
                top = m.split(".")[0]
                if os.path.isfile(os.path.join(EVE, top, "__init__.py")) and top not in NOT_SERVICE:
                    got.add(top)
    return got


class Ships(unittest.TestCase):
    def shipped_packages(self):
        m = re.search(r'^PKGS="([^"]*)"', INSTALL, re.M)
        self.assertTrue(m, "install.sh names the service's packages in PKGS")
        return set(m.group(1).split())

    def test_every_package_of_the_service_is_installed(self):
        self.assertTrue({"eveapi", "webfront", "labyaml", "movein"} <= set(packages()))
        self.assertEqual(self.shipped_packages(), set(packages()))
        self.assertLessEqual(imported_locals(), self.shipped_packages())
        self.assertRegex(INSTALL, r'for p in \$PKGS; do .*install -m 644 \$S/\$p/\*\.py \$O/\$p/')
        self.assertRegex(INSTALL, r'(?m)^O=/opt/twinax ')

    def test_every_data_folder_read_beside_the_code_is_installed(self):
        # what the modules read from their own folder: devdefs.DEVICES (+ store.TESTED's list), devtypes.SHIPPED (+ recipes), catalogue.FILE,
        # store.NAMING
        for path in (r"\$S/devices/\*\.yaml \$S/devices/tested\.json \$O/devices/", r"\$S/devtypes/\*\.json \$O/devtypes/",
                     r"\$S/devtypes/recipes/", r"\$S/catalogue/\*\.json \$O/catalogue/", r"\$S/naming\.json \$O/"):
            self.assertRegex(INSTALL, path)

    def test_the_master_package_carries_what_install_sh_installs(self):
        """tools/build-master/payload.sh (the deb's, rpm's and tar's files) packs an allow-list and then runs install.sh:
        a folder missing from the list is missing from the package, whatever install.sh says."""
        deb = open(os.path.join(EVE, "..", "tools", "build-master", "payload.sh"), encoding="utf-8").read()
        allow = set(re.search(r'ALLOW="([^"]*)"', deb).group(1).split())
        self.assertFalse({"php"} & allow or [a for a in allow if a.endswith(".conf")])       # nothing of EVE-NG's (A21)
        self.assertLessEqual(self.shipped_packages() | {"devices", "devtypes", "catalogue", "naming.json"}, allow)

    def test_the_master_package_refuses_a_machine_in_another_servers_cluster(self):
        """A workstation in a cluster never becomes a server beside its agent (owner, 12-25)."""
        import subprocess, tempfile
        pre = os.path.join(EVE, "..", "tools", "build-master", "preinst")
        with tempfile.TemporaryDirectory() as t:
            agent, data = os.path.join(t, "agent"), os.path.join(t, "data")
            os.makedirs(agent); os.makedirs(os.path.join(data, "cluster"))
            bin_ = os.path.join(t, "bin")                                             # this machine's addresses, the test's alone
            os.makedirs(bin_)
            with open(os.path.join(bin_, "ip"), "w") as f:
                f.write("#!/bin/sh\necho '1: lo    inet 127.0.0.1/8 scope host lo'\necho '2: eth0    inet 10.0.0.15/24 brd 10.0.0.255 scope global eth0'\n")
            os.chmod(os.path.join(bin_, "ip"), 0o755)
            env = {**os.environ, "PATH": bin_ + ":" + os.environ["PATH"], "TWINAX_EVE_ROOT": os.path.join(t, "none"), "TWINAX_SYSTEMD_RUN": t,
                   "TWINAX_AGENT_DIR": agent, "TWINAX_DATA": data, "TWINAX_AGENT_BIN": pre}   # its agent is installed
            def master(m):
                with open(os.path.join(agent, "master.json"), "w") as f:
                    f.write('{"m": "%s", "p": 8491}' % m)
            run = lambda how="install": subprocess.run(["sh", pre, how], env=env, capture_output=True, text=True, timeout=30)
            def put(d, text):
                with open(os.path.join(d, "ca.pem"), "w") as f:
                    f.write(text)
            self.assertEqual(run().returncode, 0)                                     # an agent nobody paired
            put(agent, "theirs")
            master("10.0.0.1")                                                        # not 10.0.0.15, though it begins it
            r = run()
            self.assertEqual(r.returncode, 1)
            self.assertIn("cluster of another twinax lab server (10.0.0.1)", r.stderr)
            self.assertIn("sudo twinax-agent unpair", r.stderr)                       # that server may be gone for good
            for own in ("10.0.0.15", "127.0.0.1"):                                    # its own server, removed with its data
                master(own)
                self.assertEqual(run().returncode, 0, own)
            master("10.0.0.1")
            put(os.path.join(data, "cluster"), "ours")                                # it was a server once: still another's
            self.assertEqual(run().returncode, 1)
            self.assertEqual(run("upgrade").returncode, 0)                            # a server that runs is never cut off its updates
            put(agent, "ours")
            self.assertEqual(run().returncode, 0)                                     # its own server installed again

    def test_the_master_package_refuses_a_machine_with_eve_ng_before_anything_changes(self):
        """Second review 12-06, item 6: the refusal was only install.sh in postinst, after dpkg had unpacked the package
        and apt had upgraded twinax-agent. Now preinst refuses beside any /opt/unetlab, and the agent's preinst on an EVE-NG
        master. Never a Conflicts/Breaks/Replaces on EVE-NG: apt resolves it by REMOVING EVE-NG (third review, item 1)."""
        import subprocess, tempfile
        tools = os.path.join(EVE, "..", "tools")
        for b in ("build-master-deb.sh", "build-master-rpm.sh"):
            self.assertNotRegex(open(os.path.join(tools, b), encoding="utf-8").read(), r"(?mi)^(Conflicts|Breaks|Replaces|Obsoletes):.*eve")
        pre = open(os.path.join(tools, "build-master", "preinst"), encoding="utf-8").read()
        self.assertIn('for s in preinst postinst prerm postrm; do install -m 755 "$B/$s" "$P/DEBIAN/$s"',
                      open(os.path.join(tools, "build-master-deb.sh"), encoding="utf-8").read())
        with tempfile.TemporaryDirectory() as t:
            # every script runs with a systemctl that only logs, and the machine's state given by the test alone: never the
            # real service nor this machine's own /opt (fifth review 12-06, item 1: red on server-1, real systemctl)
            bin_, log = os.path.join(t, "bin"), os.path.join(t, "systemctl.log")
            os.makedirs(bin_)
            with open(os.path.join(bin_, "systemctl"), "w") as f:
                f.write(f'#!/bin/sh\necho "$*" >> {log}\nexit 0\n')
            os.chmod(os.path.join(bin_, "systemctl"), 0o755)
            base = {**os.environ, "PATH": bin_ + ":" + os.environ["PATH"], "TWINAX_MASTER_DROPIN": os.path.join(t, "no-dropin")}
            run = lambda root, *a: subprocess.run(["sh", "-c", pre, "preinst", *a], env={**base, "TWINAX_EVE_ROOT": root},
                                                  capture_output=True, text=True, timeout=30)
            os.makedirs(os.path.join(t, "eve", "html"))
            base["TWINAX_AGENT_CODE"] = os.path.join(t, "no-agent")
            r = run(os.path.join(t, "eve"), "install")
            self.assertEqual(r.returncode, 1)
            self.assertIn("this machine has EVE-NG", r.stderr)
            self.assertNotIn("twinax-agent", r.stderr)
            # full review 12-06, A15: the agent given in the same command is in place already: the refusal says it stays
            base["TWINAX_AGENT_CODE"] = os.path.join(t, "agent.py")
            open(base["TWINAX_AGENT_CODE"], "w").close()
            r = run(os.path.join(t, "eve"), "install")
            self.assertEqual(r.returncode, 1)
            self.assertIn("twinax-agent, if it was installed with it, stays on this machine", r.stderr)
            self.assertIn("apt remove twinax-agent", r.stderr)
            del base["TWINAX_AGENT_CODE"]
            self.assertEqual(run(os.path.join(t, "eve"), "upgrade").returncode, 1)
            self.assertEqual(run(os.path.join(t, "none"), "install").returncode, 0)
            agent = open(os.path.join(EVE, "agent", "debian", "preinst"), encoding="utf-8").read()
            dropin = os.path.join(t, "twinax-master.conf")
            arun = lambda root, **k: subprocess.run(["sh", "-c", agent, "preinst", "upgrade"], capture_output=True, text=True,
                                                    timeout=30, env={**base, "TWINAX_EVE_ROOT": root, "TWINAX_MASTER_DROPIN": dropin, **k})
            self.assertNotIn("EVE-NG master", arun(os.path.join(t, "eve")).stderr)      # EVE but not a master: as before
            open(dropin, "w").close()
            r = arun(os.path.join(t, "eve"))                                            # EVE-NG and the master's drop-in
            self.assertEqual(r.returncode, 1)
            self.assertIn("this machine is an EVE-NG master: nothing was changed", r.stderr)
            self.assertNotIn("EVE-NG master", arun(os.path.join(t, "none")).stderr)     # a master without EVE-NG
            # fourth review, item 1: dpkg runs the old prerm (stops the agent) before this preinst refuses: the agent
            # must end started, and the old postinst's abort-upgrade starts it too
            open(log, "w").close()
            env = {**base, "TWINAX_EVE_ROOT": os.path.join(t, "eve"), "TWINAX_MASTER_DROPIN": dropin}   # an EVE-NG master
            deb = os.path.join(EVE, "agent", "debian")
            subprocess.run(["sh", os.path.join(deb, "prerm"), "upgrade"], env=env, check=True, timeout=30)
            r = subprocess.run(["sh", os.path.join(deb, "preinst"), "upgrade"], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 1)
            verbs = [l for l in open(log).read().splitlines() if "twinax-agent.service" in l]
            self.assertEqual(verbs[-1], "start twinax-agent.service", verbs)
            open(log, "w").close()
            subprocess.run(["sh", os.path.join(deb, "postinst"), "abort-upgrade", "1.0"], env=env, check=True, timeout=30)
            self.assertIn("start twinax-agent.service", open(log).read())
            # full review 12-06, A14: an upgrade's prerm no longer stops the agent (a failed unpack left it down); the new
            # postrm's abort-upgrade starts one an older prerm stopped
            open(log, "w").close()
            subprocess.run(["sh", os.path.join(deb, "prerm"), "upgrade", "0.8.0"], env=env, check=True, timeout=30)
            self.assertNotIn("stop", open(log).read())
            subprocess.run(["sh", os.path.join(deb, "postrm"), "abort-upgrade", "0.8.0"], env=env, check=True, timeout=30)
            self.assertIn("start twinax-agent.service", open(log).read())

    def test_the_store_names_no_icon_file(self):
        """Third review 12-06, item 8: store's container icon was EVE-NG's own file, which twinax does not ship. Since the
        look work (row 5: 52 icon requests answered 404) the page draws a product by its kind and no file is named."""
        src = open(os.path.join(EVE, "store.py"), encoding="utf-8").read()
        named = [l.strip() for l in src.splitlines() if "/images/icons/" in l and "/images/icons/uploaded/{pack}/" not in l]   # a person's own sets
        self.assertEqual(named, [])

    def test_the_readers_still_read_where_install_sh_puts_them(self):
        src = {f: open(os.path.join(EVE, f), encoding="utf-8").read() for f in ("devdefs.py", "devtypes.py", "catalogue.py", "store.py")}
        self.assertIn('Path(__file__).resolve().parent / "devices"', src["devdefs.py"])
        self.assertIn('SHIPPED = os.path.join(HERE, "devtypes")', src["devtypes.py"])
        self.assertIn('"catalogue", "labs.json"', src["catalogue.py"])
        self.assertIn('"naming.json"', src["store.py"])


if __name__ == "__main__":
    unittest.main()

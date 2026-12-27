"""Automatic clouds (lane L8, contract C6): one cloud per real card found by what the kernel reports, Wi-Fi by a method
access points accept, NAT and private networks made on use and taken down when unused, TAP and UDP cloud ports, old
labs' pnet0..9 mapped, link-local frames carried by every bridge twinax owns, firewall rules through what the machine runs.

The pure tests fake the host. `Kernel` runs each scenario of clouds_netns.py in a network namespace of its own made by an
unprivileged user (`unshare -Urnm`): real veths, bridges, tc, iptables/nftables and dnsmasq, real frames; nothing of the
host is touched. Where unprivileged user namespaces are off, those tests skip (the lead runs them as root with
`sudo unshare -rnm`, see the L8 report)."""
import json, os, shutil, socket, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.path.join(HERE, "..", "..", "agent")
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, AGENT)
import outside  # noqa: E402


def fake_sysfs(spec):
    """spec: {name: {"type", "address", "device", "wireless", "bridge", "bonding", "master", "brif", "tun_flags", "flags"}}."""
    d = tempfile.mkdtemp()
    for name, s in spec.items():
        p = os.path.join(d, name)
        os.makedirs(p)
        for f in ("type", "address", "tun_flags", "flags", "mtu"):
            if f in s:
                with open(os.path.join(p, f), "w") as fh:
                    fh.write(str(s[f]) + "\n")
        for flag in ("wireless", "bonding"):
            if s.get(flag):
                os.makedirs(os.path.join(p, flag))
        if s.get("device"):                                   # as the kernel has it: a link to the device on its bus
            bus = os.path.join(d, "devices", str(s["device"]))
            os.makedirs(bus, exist_ok=True)
            os.symlink(bus, os.path.join(p, "device"))
        if s.get("bridge"):
            os.makedirs(os.path.join(p, "bridge"))
            for k, v in (s.get("bridge") if isinstance(s.get("bridge"), dict) else {}).items():
                with open(os.path.join(p, "bridge", k), "w") as fh:
                    fh.write(str(v) + "\n")
            os.makedirs(os.path.join(p, "brif"))
            for m in s.get("brif", ()):
                open(os.path.join(p, "brif", m), "w").close()
    for name, s in spec.items():
        if s.get("master"):
            os.symlink(os.path.join(d, s["master"]), os.path.join(d, name, "master"))
    return d


def router(dev=None, extra=None):
    """A fake `run`: the default route leaves by `dev`; `extra` answers other commands by their first words."""
    calls = []

    def run(cmd):
        calls.append(list(cmd))
        if cmd[:4] == ["ip", "-4", "-o", "route"] and "default" in cmd:
            return (0, f"default via 192.0.2.254 dev {dev} proto static\n") if dev else (0, "")
        for k, v in (extra or {}).items():
            if " ".join(cmd).startswith(k):
                return v
        return (0, "")
    run.calls = calls
    return run


def kernel(sysfs, run):
    """`run` plus what the kernel does with `ip link del`: the device leaves the fake sysfs and every bridge it was in."""
    def k(cmd):
        rc, out = run(cmd)
        if rc == 0 and cmd[:4] == ["ip", "link", "del", "dev"]:
            shutil.rmtree(os.path.join(sysfs, cmd[4]), ignore_errors=True)
            for d in os.listdir(sysfs):
                if os.path.lexists(os.path.join(sysfs, d, "brif", cmd[4])):
                    os.remove(os.path.join(sysfs, d, "brif", cmd[4]))
        return rc, out
    k.calls = run.calls
    return k


HOST = {
    "lo": {"type": 772, "address": "00:00:00:00:00:00"},
    "eno1": {"type": 1, "address": "AA:00:00:00:00:01", "device": "pci0000:00/0000:00:1f.6"},
    "enp3s0": {"type": 1, "address": "aa:00:00:00:00:02", "device": "pci0000:00/0000:03:00.0", "master": "br0"},
    "br0": {"type": 1, "address": "aa:00:00:00:00:02", "bridge": True, "brif": ["enp3s0"]},
    "wlp2s0": {"type": 1, "address": "aa:00:00:00:00:03", "device": "pci0000:00/0000:02:00.0", "wireless": True},
    "bond0": {"type": 1, "address": "aa:00:00:00:00:04", "bonding": True},
    "eth8": {"type": 1, "address": "aa:00:00:00:00:08", "device": "pci0000:00/0000:08:00.0", "master": "bond0"},
    "veth1": {"type": 1, "address": "aa:00:00:00:00:09"},
    "docker0": {"type": 1, "address": "aa:00:00:00:00:0a", "bridge": True},
    "wwan0": {"type": 65534, "device": "usb1/1-1"},
    "tap7": {"type": 1, "address": "aa:00:00:00:00:0b", "tun_flags": "0x1002"},
    "tun3": {"type": 65534, "tun_flags": "0x1001"},
    "nt0123456701": {"type": 1, "tun_flags": "0x1002"},
}


class Ids(unittest.TestCase):
    def test_cloud_ids_parse_and_nothing_else_does(self):
        self.assertEqual(outside.parse("card:enp3s0"), ("card", "enp3s0"))
        self.assertEqual(outside.parse("nat"), ("nat", None))
        self.assertEqual(outside.parse("private:3"), ("private", 3))
        self.assertEqual(outside.parse("tap:tap0"), ("tap", "tap0"))
        self.assertEqual(outside.parse("udp:10000:192.0.2.9:10001"), ("udp", (10000, "192.0.2.9", 10001)))
        self.assertEqual(outside.parse("udp:10000:[2001:db8::1]:10001"), ("udp", (10000, "2001:db8::1", 10001)))
        self.assertEqual(outside.parse("udp:10000:peer.example:10001"), ("udp", (10000, "peer.example", 10001)))
        for bad in ("", "pnet0", "default", "bridge", "card:", "card:a/b", "card:" + "x" * 16, "private:x", "udp:0:h:1",
                    "udp:1:h:70000", "udp:1::2", "tap:../x", "nat2", None,
                    # audit 12-13, E2-04: the root relay never reaches this machine's own services nor opens a low port
                    "udp:10000:127.0.0.1:323", "udp:10000:[::1]:53", "udp:10000:[::ffff:127.0.0.1]:53", "udp:10000:0.0.0.0:22", "udp:10000:localhost:53",
                    "udp:10000:[fe80::1]:10001", "udp:10000:169.254.1.1:1", "udp:10000:224.0.0.1:1",
                    "udp:10000:255.255.255.255:1", "udp:323:192.0.2.9:10001"):
            self.assertIsNone(outside.parse(bad), bad)

    def test_a_udp_tunnel_cloud_is_named_by_an_administrator_only(self):
        src = open(os.path.join(HERE, "..", "..", "live.py"), encoding="utf-8").read()
        body = src[src.index("def do_op("):src.index("# ------------------------------------------------------------------ runtime")]
        self.assertLess(body.index('startswith("udp:")'), body.index("lab = engine.get(path)"))   # refused before the lab is read
        self.assertIn('user.get("role") != "admin"', body)

    def test_names_fit_linux_and_never_look_like_the_agents_own(self):
        n = outside.names("udp:65535:[2001:db8::1234:5678:9abc]:65535")
        self.assertTrue(all(len(v) <= 15 for v in n.values()))
        self.assertEqual(outside.names("card:eth0"), outside.names("card:eth0"))
        self.assertNotEqual(outside.names("card:eth0")["bridge"], outside.names("card:eth1")["bridge"])
        import twinaxnames
        for v in n.values():
            self.assertFalse(any(rx.fullmatch(v) for rx in twinaxnames.OWNED.values()), v)   # the agent's sweep never takes one

    def test_a_lab_network_names_its_cloud(self):
        self.assertEqual(outside.tag_of({"type": "card:eno1"}), "card:eno1")
        self.assertEqual(outside.tag_of({"type": "bridge", "cloud": "private:2"}), "private:2")
        self.assertEqual(outside.tag_of({"type": "pnet0"}), "default")                  # old labs exactly as before
        self.assertEqual(outside.tag_of({"type": "pnet9"}), "pnet9")
        self.assertIsNone(outside.tag_of({"type": "bridge"}))
        view = {"nodes": {1: {"interfaces": {0: {"network_id": 1}, 1: {"network_id": 2}}}},
                "networks": {1: {"type": "nat"}, 2: {"type": "pnet3"}}}
        self.assertEqual(outside.tags_of_node(view, 1), ["nat", "pnet3"])


class Cards(unittest.TestCase):
    def setUp(self):
        self.sysfs = fake_sysfs(HOST)

    def tearDown(self):
        shutil.rmtree(self.sysfs)

    def test_real_cards_only_default_first_wired_before_wifi(self):
        got = outside.cards(self.sysfs, router("br0"))
        self.assertEqual([(c["iface"], c["kind"], c["bridge"], c["default"], c["index"]) for c in got],
                         [("enp3s0", "wired", "br0", True, 0),           # the default route leaves by its bridge
                          ("bond0", "wired", None, False, 1),             # a bond is a card, its members are not
                          ("eno1", "wired", None, False, 2),
                          ("wlp2s0", "wifi", None, False, 3)])
        self.assertEqual(got[2]["mac"], "aa:00:00:00:00:01")
        self.assertEqual([outside.method_of(c) for c in got], ["bridge", "direct", "direct", "shared-mac"])

    def test_no_route_no_sysfs(self):
        self.assertEqual([c["default"] for c in outside.cards(self.sysfs, router(None))], [False] * 4)
        self.assertEqual(outside.cards("/nonexistent-sysfs", router("eth0")), [])

    def test_old_clouds_never_map_by_card_number(self):
        """Audit 12-08, M80: Cloud<n> took the card whose number was n, and that number moves with a new card or a new
        default route: a device landed on another physical network. Unfixed, Cloud0 is the default route's card,
        Cloud9 the NAT cloud, any other a private network."""
        have = outside.cards(self.sysfs, router("br0"))
        self.assertEqual([outside.map_legacy(n, have) for n in range(10)],
                         ["card:enp3s0"] + [f"private:{n}" for n in range(1, 9)] + ["nat"])

    def test_a_lan_cloud_is_the_card_on_that_network_on_any_machine(self):
        addrs = json.dumps([{"ifname": "br0", "addr_info": [{"local": "192.168.1.5", "prefixlen": 24}]},
                            {"ifname": "eno1", "addr_info": [{"local": "10.9.0.7", "prefixlen": 16}]}])
        run = router("br0", {"ip -j -4 addr": (0, addrs)})
        have = outside.cards(self.sysfs, run)
        self.assertEqual({c["iface"]: c["nets"] for c in have},
                         {"enp3s0": ["192.168.1.0/24"], "bond0": [], "eno1": ["10.9.0.0/16"], "wlp2s0": []})
        self.assertEqual(outside.lan_tag("10.9.0.0/16"), "lan:10.9.0.0-16")
        self.assertEqual(outside.parse("lan:10.9.0.0-16"), ("lan", "10.9.0.0/16"))
        for bad in ("lan:10.9.0.1-16", "lan:10.9.0.0/16", "lan:x"):
            self.assertIsNone(outside.parse(bad), bad)
        rows = outside.offered("/nonexistent", run, self.sysfs)
        self.assertTrue(outside.can("lan:10.9.0.0-16", rows) and outside.can("lan:192.168.1.0-24", rows))
        self.assertFalse(outside.can("lan:10.8.0.0-16", rows))
        c = outside.Clouds(run, self.sysfs, state_dir=self.sysfs)
        self.assertEqual(c.resolve("lan:192.168.1.0-24"), ("bridge", "br0"))
        got = c.resolve("lan:10.9.0.0-16")
        self.assertEqual((got[0], got[1], got[2]["iface"]), ("cloud", "card:eno1", "eno1"))   # made as that card's cloud
        self.assertIsNone(c.resolve("lan:10.8.0.0-16"))

    def test_host_taps_are_the_users_only(self):
        self.assertEqual(outside.host_taps(self.sysfs), ["tap7"])

    def test_what_a_machine_offers(self):
        rows = outside.offered("/nonexistent", router("eno1"), self.sysfs)
        by = {r["tag"]: r for r in rows}
        self.assertEqual(by["default"], {"tag": "default", "iface": "eno1", "usable": True, "kind": "wired", "method": "direct"})
        self.assertEqual(by["card:wlp2s0"]["method"], "shared-mac")
        self.assertEqual(by["card:enp3s0"]["iface"], "br0")
        self.assertEqual({f"pnet{n}" for n in range(10)} - set(by), set())
        for t in ("nat", "tap:tap7", "private:*", "udp:*"):
            self.assertTrue(by[t]["usable"], t)
        self.assertNotIn("tap:nt0123456701", by)
        self.assertTrue(outside.can("private:42", rows) and outside.can("udp:1:h:2", rows) and outside.can("card:eno1", rows))
        self.assertFalse(outside.can("card:eth5", rows) or outside.can("tap:tap9", rows))
        self.assertEqual(outside.offers({"outside": rows}, ["nat", "card:eth5", "private:1"]), ["nat", "private:1"])

    def test_a_file_tag_stays_what_the_file_says(self):
        f = os.path.join(self.sysfs, "outside.json")
        with open(f, "w") as fh:
            json.dump({"default": "br0", "lab": "docker0"}, fh)
        by = {r["tag"]: r for r in outside.offered(f, router("eno1"), self.sysfs)}
        self.assertEqual(by["default"]["iface"], "br0")
        self.assertEqual(by["lab"]["iface"], "docker0")

    def test_old_report_unchanged_for_old_callers(self):
        [row] = outside.report("/nonexistent", router("eno1"), self.sysfs)
        self.assertFalse(row["usable"])
        self.assertEqual(outside.offers({"outside": [{"tag": "pnet1", "usable": True}]}, ["pnet1", "pnet2"]), ["pnet1"])


class Resolve(unittest.TestCase):
    def setUp(self):
        self.sysfs = fake_sysfs({**HOST, "pnet3": {"type": 1, "bridge": True}, "pnet9": {"type": 1, "bridge": True}})
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.sysfs)
        shutil.rmtree(self.tmp)

    def clouds(self, run, path=None):
        return outside.Clouds(run, sysfs=self.sysfs, path=path, state_dir=self.tmp)

    def test_what_each_tag_is_here(self):
        nat_on_pnet9 = {"ip -4 -o addr show": (0, "9: pnet9    inet 172.29.129.254/24 brd 172.29.129.255 scope global pnet9\n")}
        c = self.clouds(router("eno1", nat_on_pnet9))
        self.assertEqual(c.resolve("default")[:2], ("cloud", "card:eno1"))
        self.assertEqual(c.resolve("pnet3"), ("bridge", "pnet3"))                     # EVE's bridge while it exists
        self.assertEqual(c.resolve("pnet0")[:2], ("cloud", "card:eno1"))
        self.assertEqual(c.resolve("pnet1")[:2], ("cloud", "private:1"))                # never a card by its number (M80)
        self.assertEqual(c.resolve("pnet9"), ("bridge", "pnet9"))
        self.assertEqual(c.resolve("nat"), ("bridge", "pnet9"))                       # core's NAT on EVE: never a second one
        self.assertEqual(c.resolve("card:enp3s0"), ("bridge", "br0"))                 # a card in a host bridge: that bridge
        self.assertEqual(c.resolve("pnet5")[:2], ("cloud", "private:5"))
        self.assertEqual(c.resolve("tap:tap7")[:2], ("cloud", "tap:tap7"))
        for none in ("tap:tap9", "card:eth5", "lab", "bridge", ""):
            self.assertIsNone(c.resolve(none), none)

    def test_default_on_a_bridge_and_the_file_first(self):
        f = os.path.join(self.tmp, "outside.json")
        with open(f, "w") as fh:
            json.dump({"pnet5": "br0", "x": "eno1"}, fh)
        c = self.clouds(router("br0"), f)
        self.assertEqual(c.resolve("default"), ("bridge", "br0"))
        self.assertEqual(c.resolve("pnet5"), ("bridge", "br0"))
        self.assertIsNone(c.resolve("x"))                                             # the file names no bridge: as before

    def test_ensure_never_raises(self):
        def boom(cmd):
            raise RuntimeError("host gone")
        with self.assertLogs("twinax-agent", "ERROR"):
            self.assertIsNone(self.clouds(boom).ensure("private:1"))
        self.assertIsNone(self.clouds(router("eno1")).ensure("nonsense"))


class Firewall(unittest.TestCase):
    def test_backend_by_what_answers(self):
        self.assertEqual(outside.firewall(router(None, {"firewall-cmd --state": (0, "running")})), "firewalld")
        self.assertEqual(outside.firewall(router(None, {"firewall-cmd": (252, "not running")})), "iptables")
        self.assertEqual(outside.firewall(router(None, {"firewall-cmd": (127, ""), "iptables": (127, "")})), "nftables")
        self.assertIsNone(outside.firewall(router(None, {"firewall-cmd": (127, ""), "iptables": (127, ""), "nft": (127, "")})))

    def test_nat_rules_are_todays_rules(self):
        """core.nat_rules (EVE's pnet9) and the NAT cloud insert the same iptables rules, in the same order."""
        got = outside.ipt_rules("nat", "pnet9", "172.29.129.0/24", block_lan=True)
        self.assertEqual(got[0], ("nat", ["POSTROUTING", "-s", "172.29.129.0/24", "!", "-d", "172.29.129.0/24", "-j", "MASQUERADE"]))
        self.assertEqual(got[-2], ("filter", ["INPUT", "-i", "pnet9", "-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"]))
        self.assertEqual(got[-1], ("filter", ["FORWARD", "-i", "pnet9", "-o", "pnet9", "-j", "ACCEPT"]))   # E2-10
        self.assertEqual(len(got), 11)
        self.assertEqual(len(outside.ipt_rules("nat", "x", "n", block_lan=False)), 5)

    def test_a_resolver_inside_the_lan_stays_reachable_for_names_only(self):
        """Audit 12-13, E2-02: the host's resolver is the home router (192.168.1.1, from systemd-resolved); the LAN block
        rejected port 53 to it and NAT devices had no names. Port 53 to it passes; the rest of the LAN stays shut."""
        dns = ["192.168.1.1", "1.1.1.1"]
        got = outside.ipt_rules("nat", "nb1", "172.29.129.0/24", block_lan=True, dns=dns)
        allow = [r for t, r in got if "53" in r]
        self.assertEqual(sorted((r[0], r[r.index("-p") + 1]) for r in allow), [("FORWARD", "tcp"), ("FORWARD", "udp"), ("INPUT", "tcp"), ("INPUT", "udp")])
        self.assertTrue(all(r[r.index("-d") + 1] == "192.168.1.1" and r[-1] == "ACCEPT" for r in allow))   # 1.1.1.1 needs none
        self.assertGreater(got.index(("filter", allow[0])), got.index(("filter", ["FORWARD", "-i", "nb1", "-d", "192.168.0.0/16", "-j", "REJECT"])))
        nft = outside.nft_rules("nat", "nb1", "172.29.129.0/24", block_lan=True, dns=dns)
        fwd = next(l for l in nft.splitlines() if "chain forward" in l)
        self.assertLess(fwd.index("ip daddr { 192.168.1.1 } meta l4proto { udp, tcp } th dport 53 accept"), fwd.index("reject"))
        self.assertNotIn("dport 53", outside.nft_rules("nat", "nb1", "n", block_lan=True, dns=["1.1.1.1"]))
        self.assertEqual(outside.ipt_rules("nat", "x", "n", block_lan=False, dns=dns), outside.ipt_rules("nat", "x", "n", block_lan=False))

    def test_firewalld_binds_the_bridge_and_uses_a_table_of_its_own(self):
        tmp = tempfile.mkdtemp()
        try:
            run = router(None, {"firewall-cmd --state": (0, "running")})
            c = outside.Clouds(run, sysfs="/nonexistent", state_dir=tmp)
            self.assertTrue(c._fw("add", "shared-mac", "nc00000001", "172.29.140.0/24", "wlp2s0"))
            cmds = [" ".join(x) for x in run.calls]
            self.assertIn("firewall-cmd --zone=trusted --add-interface=nc00000001", cmds)
            self.assertIn("firewall-cmd --permanent --zone=trusted --add-interface=nc00000001", cmds)
            self.assertIn(f"nft -f {tmp}/nc00000001.nft", cmds)
            with open(f"{tmp}/nc00000001.nft") as fh:
                self.assertIn('oifname "wlp2s0" masquerade', fh.read())
            run.calls.clear()
            c._fw("del", "shared-mac", "nc00000001", "172.29.140.0/24", "wlp2s0")
            cmds = [" ".join(x) for x in run.calls]
            self.assertIn("firewall-cmd --permanent --zone=trusted --remove-interface=nc00000001", cmds)
            self.assertIn("nft delete table ip nc00000001", cmds)
            self.assertFalse(any(x.startswith("nft -f") for x in cmds))
        finally:
            shutil.rmtree(tmp)


class Flood(unittest.TestCase):
    def bridge(self, mask, ports, stp=0):
        return fake_sysfs({"nb5": {"type": 1, "bridge": {"group_fwd_mask": mask, "stp_state": stp}, "brif": ports}})

    def test_groups_a_stock_kernel_refuses(self):
        for mask, want in (("0xfff8", [1, 2]), ("0xffff", []), ("0x0", list(range(1, 16))), ("0x4000", [g for g in range(1, 16) if g != 14])):
            d = self.bridge(mask, [])
            self.assertEqual(outside.refused_groups("nb5", d), want, mask)
            shutil.rmtree(d)
        d = self.bridge("0xfff8", [], stp=1)
        self.assertEqual(outside.refused_groups("nb5", d), [])                       # a bridge running STP: its BPDUs are its own
        shutil.rmtree(d)

    def test_every_port_mirrors_to_every_other_in_batches(self):
        ports = [f"nt{i:012x}" for i in range(35)]
        d = self.bridge("0xfff8", ports)
        try:
            run = router(None, {"tc -j filter show dev nt000000000000": (0, json.dumps([{"pref": 48902}, {"pref": 48950}, {"pref": 1}])),
                                "tc qdisc show dev nt000000000000": (0, "qdisc clsact ffff: parent ffff:fff1")})
            cmds = outside.flood_cmds("nb5", run, d)
            first = [c for c in cmds if c[4] == ports[0]]
            self.assertNotIn(["tc", "qdisc", "add", "dev", ports[0], "clsact"], first)          # it has one: never touched
            self.assertIn(["tc", "qdisc", "add", "dev", ports[1], "clsact"], cmds)
            prefs = sorted(int(c[7]) for c in first if c[1:3] == ["filter", "replace"])
            self.assertEqual(prefs, [48901, 48902, 48917, 48918])                               # 2 groups x 2 batches
            b0 = next(c for c in first if c[2] == "replace" and c[7] == "48902")
            self.assertEqual(b0.count("mirror"), 30)
            self.assertEqual(b0[-2:], ["action", "continue"])
            b1 = next(c for c in first if c[2] == "replace" and c[7] == "48918")
            self.assertEqual(b1.count("mirror"), 4)
            self.assertEqual(b1[-2:], ["action", "drop"])
            self.assertIn(["tc", "filter", "del", "dev", ports[0], "ingress", "pref", "48950"], first)   # stale: ours, gone
            self.assertNotIn(["tc", "filter", "del", "dev", ports[0], "ingress", "pref", "1"], first)    # a stop: never ours
        finally:
            shutil.rmtree(d)

    def test_a_lone_port_or_a_patched_kernel_needs_nothing(self):
        d = self.bridge("0xfff8", ["p1"])
        self.assertEqual(outside.flood_cmds("nb5", router(None), d), [])
        shutil.rmtree(d)
        d = self.bridge("0xffff", ["p1", "p2"])
        self.assertEqual(outside.flood_cmds("nb5", router(None), d), [])
        shutil.rmtree(d)


class Release(unittest.TestCase):
    def test_unused_clouds_go_the_nat_cloud_and_used_ones_stay(self):
        sysfs = fake_sysfs({"nc00000001": {"type": 1, "bridge": True, "brif": ["nc00000001u"]},
                            "nc00000002": {"type": 1, "bridge": True, "brif": ["nc00000002u", "nt0123456701"]},
                            "nc00000003": {"type": 1, "bridge": True, "brif": []},
                            "nc00000004": {"type": 1, "bridge": True, "brif": ["nc00000004r"]}})
        tmp = tempfile.mkdtemp()
        try:
            run = kernel(sysfs, router(None, {"iptables -w -S": (0, "")}))
            c = outside.Clouds(run, sysfs=sysfs, state_dir=tmp, stop=lambda unit: run(["stop", unit]), settings=f"{tmp}/nat.json")
            c.fw = "iptables"
            c._save({"nc00000001": {"kind": "direct", "card": "eno1", "promisc_raised": True},
                     "nc00000002": {"kind": "direct", "card": "eno2"},
                     "nc00000003": {"kind": "nat", "net": outside.NAT_NET},
                     "nc00000004": {"kind": "relay", "unit": "twinaxcloud-nc00000004"},
                     "nc0000000f": {"kind": "private", "net": "172.29.131.0/24"}})       # its bridge is gone already
            self.assertEqual(c.release_unused(), ["nc00000001", "nc00000003", "nc00000004", "nc0000000f"])   # a NAT never
            # switched on by the master (a member made it on use) goes like any cloud (full review 12-06, B10)
            cmds = [" ".join(x) for x in run.calls]
            self.assertIn(f"tc filter del dev eno1 ingress pref {outside.CARD_PREF}", cmds)
            self.assertIn("ip link set dev eno1 promisc off", cmds)
            self.assertIn("stop twinaxcloud-nc00000004", cmds)
            self.assertIn("iptables -w -t filter -D INPUT -i nc0000000f -j REJECT", cmds)
            self.assertFalse(any("eno2" in x for x in cmds))
            self.assertEqual(sorted(c._state()), ["nc00000002"])
        finally:
            shutil.rmtree(sysfs)
            shutil.rmtree(tmp)

    def test_the_packages_removal_takes_the_nat_cloud_too(self):
        """Audit 12-13, E2-09: a removed agent left the NAT cloud routing, its dnsmasq answering."""
        sysfs = fake_sysfs({"nc00000003": {"type": 1, "bridge": True, "brif": []}})
        tmp = tempfile.mkdtemp()
        try:
            run = kernel(sysfs, router(None, {"iptables -w -S": (0, "")}))
            c = outside.Clouds(run, sysfs=sysfs, state_dir=tmp, stop=lambda unit: run(["stop", unit]), settings=f"{tmp}/nat.json")
            c.fw, c._nat_kept = "iptables", (lambda: True)                       # the master's switch says on
            c._save({"nc00000003": {"kind": "nat", "net": outside.NAT_NET}})
            self.assertEqual(c.release_unused(), [])                              # an agent pass keeps it
            self.assertEqual(c.release_unused(everything=True), ["nc00000003"])
            self.assertEqual(c._state(), {})
        finally:
            shutil.rmtree(sysfs)
            shutil.rmtree(tmp)

    def test_a_cloud_whose_record_was_lost_still_goes_whole(self):
        sysfs = fake_sysfs({"nc00000009": {"type": 1, "bridge": True, "brif": ["nc00000009u"]},
                            "nc00000009p": {"type": 1}, "nc00000009u": {"type": 1}})
        tmp = tempfile.mkdtemp()
        try:
            run = kernel(sysfs, router(None, {f"tc filter show dev eno1 ingress pref {outside.CARD_PREF + 1}":
                                              (0, "filter protocol all pref 49102 matchall ... mirred (Egress Mirror to device nc00000009p) pipe")}))
            c = outside.Clouds(run, sysfs=sysfs, state_dir=tmp, cards_of=lambda: [{"iface": "eno1"}, {"iface": "eno2"}])
            self.assertEqual(c.release_unused(), ["nc00000009"])
            cmds = [" ".join(x) for x in run.calls]
            self.assertIn(f"tc filter del dev eno1 egress pref {outside.CARD_PREF + 1}", cmds)
            self.assertIn("ip link del dev nc00000009u", cmds)
            self.assertIn("ip link del dev nc00000009", cmds)
            self.assertNotIn("ip link set dev eno1 promisc off", cmds)          # unknown how it was: left as it is
            self.assertFalse(any("del dev eno2" in x for x in cmds))
        finally:
            shutil.rmtree(sysfs)
            shutil.rmtree(tmp)


    def test_a_release_that_failed_is_tried_again(self):
        sysfs = fake_sysfs({"nc00000005": {"type": 1, "bridge": True, "brif": []}})
        tmp = tempfile.mkdtemp()
        try:
            refuse = {"on": True}
            base = router(None)

            def run(cmd):
                if refuse["on"] and cmd[:3] == ["ip", "link", "del"]:
                    base.calls.append(list(cmd))
                    return 2, "RTNETLINK answers: Device or resource busy"
                return base(cmd)
            run.calls = base.calls
            c = outside.Clouds(kernel(sysfs, run), sysfs=sysfs, state_dir=tmp, settings=f"{tmp}/nat.json")
            c.fw = "iptables"
            c._save({"nc00000005": {"kind": "private", "net": "172.29.135.0/24"}})
            rule = ["iptables", "-w", "-t", "filter", "-D", "INPUT", "-i", "nc00000005", "-j", "REJECT"]
            self.assertEqual(c.release_unused(), [])
            self.assertIn("nc00000005", c._state())                       # its record stays: the next pass knows what to undo
            self.assertIn(rule, run.calls)
            run.calls.clear()
            refuse["on"] = False
            self.assertEqual(c.release_unused(), ["nc00000005"])
            self.assertEqual(c._state(), {})
            self.assertIn(rule, run.calls)                                 # its rules removed again, the second time too
        finally:
            shutil.rmtree(sysfs)
            shutil.rmtree(tmp)


class NatSwitch(unittest.TestCase):
    """The master's NAT switch (core.nat_set -> Clouds.nat) and the agent's NAT made on use agree."""

    def setUp(self):
        self.b = outside.names(outside.NAT)["bridge"]
        self.sysfs = fake_sysfs({self.b: {"type": 1, "bridge": True, "brif": ["nt0123456701"]}})
        self.tmp = tempfile.mkdtemp()
        addrs = set()
        base = router(None, {"iptables -w -t nat -C": (1, ""), "iptables -w -t filter -C": (1, "")})

        def host(cmd):                                                     # the bridge's addresses, as the kernel keeps them
            rc, out = base(cmd)
            if cmd[:3] == ["ip", "addr", "add"]:
                addrs.add(cmd[3])
            elif cmd[:3] == ["ip", "addr", "del"]:
                addrs.discard(cmd[3])
            elif cmd[:5] == ["ip", "-4", "-o", "addr", "show"] and "dev" in cmd:
                return 0, "".join(f"7: {self.b}    inet {a} scope global {self.b}\n" for a in addrs)
            return rc, out
        host.calls = base.calls
        self.run = kernel(self.sysfs, host)
        self.c = outside.Clouds(self.run, sysfs=self.sysfs, state_dir=self.tmp, settings=f"{self.tmp}/nat.json",
                                lease_dir=self.tmp, run_dir=self.tmp)
        self.c.fw = "iptables"

    def tearDown(self):
        shutil.rmtree(self.sysfs)
        shutil.rmtree(self.tmp)

    def cmds(self):
        out = [" ".join(x) for x in self.run.calls]
        self.run.calls.clear()
        return out

    def test_switched_off_with_devices_on_it_keeps_their_bridge(self):
        self.assertTrue(self.c.nat(True))
        on = self.cmds()
        self.assertIn(f"ip addr add {outside.NAT_GW}/24 dev {self.b}", on)
        self.assertTrue(any(x.startswith("systemd-run --unit=twinaxcloud-dhcp-") and " dnsmasq --keep-in-foreground " in x for x in on))   # B9
        self.assertTrue(self.c.nat(False))
        off = self.cmds()
        self.assertNotIn(f"ip link del dev {self.b}", off)                 # the devices on it keep their cables
        self.assertIn(f"iptables -w -t nat -D POSTROUTING -s {outside.NAT_NET} ! -d {outside.NAT_NET} -j MASQUERADE", off)
        self.assertIn(f"ip addr del {outside.NAT_GW}/24 dev {self.b}", off)
        self.assertEqual(self.c.ensure("nat"), self.b)                     # a device start: the bridge, never the NAT again
        start = self.cmds()
        self.assertFalse([x for x in start if x.startswith(("iptables -w -t nat -I", "iptables -w -t filter -I", "ip addr add")) or "dnsmasq" in x], start)
        self.assertEqual(self.c.release_unused(), [])                      # still used
        os.remove(os.path.join(self.sysfs, self.b, "brif", "nt0123456701"))
        self.assertEqual(self.c.release_unused(), [self.b])                # off and unused: it goes
        self.assertIn(f"ip link del dev {self.b}", self.cmds())

    def test_a_switch_that_cannot_be_written_changes_nothing(self):
        """Agy A-26: NAT was said on while the file the device starts read still said off."""
        self.assertTrue(self.c.nat(False))
        self.cmds()
        self.c.settings = f"{self.tmp}/nat.json/x"                         # a folder that cannot be: its parent is a file
        self.assertFalse(self.c.nat(True))
        self.assertIn("could not be written", self.c.why)
        self.assertEqual(self.cmds(), [])

    def test_the_lan_resolver_given_by_dhcp_is_the_one_let_through_and_taken_away(self):
        """E2-02 end to end: the DHCP answer, the accept rule and its removal name the same resolver."""
        self.c._dns = lambda: ["192.168.1.1"]
        self.assertTrue(self.c.nat(True))
        on = self.cmds()
        rule = f"FORWARD -i {self.b} -d 192.168.1.1 -p udp --dport 53 -j ACCEPT"
        self.assertIn(f"iptables -w -t filter -I {rule}", on)
        self.assertTrue(any("dnsmasq" in x and "--dhcp-option=6,192.168.1.1 " in x for x in on))
        self.c._dns = lambda: ["10.9.9.9"]                                 # the host's resolver changed meanwhile
        self.assertTrue(self.c.nat(False))
        self.assertIn(f"iptables -w -t filter -D {rule}", self.cmds())   # the one it was given is the one taken away

    def test_a_resolver_changed_while_the_cloud_stays_is_handed_out_and_the_old_one_still_let_through(self):
        """Re-audit 12-14, E2-N3: the machine moved from one router to another; a second device joined: on nftables only the
        new resolver was let through while DHCP still handed out the old one, so names failed. Real processes stand for
        dnsmasq: its command line and pid file are what the code reads."""
        procs, tables = [], []

        def spawn(unit, argv):
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *argv])
            procs.append((p, argv))
            with open(next(a for a in argv if a.startswith("--pid-file=")).split("=", 1)[1], "w") as f:
                f.write(str(p.pid))
            return True

        def stop(unit):
            for p, _ in procs:
                p.kill()
                p.wait()
        self.addCleanup(stop, None)
        self.c.spawn, self.c.stop_unit, self.c.fw = spawn, stop, "nftables"
        real = self.c.run

        def run(cmd, *a, **k):
            if cmd[:2] == ["nft", "-f"]:
                with open(cmd[2]) as f:
                    tables.append(f.read())
            return real(cmd, *a, **k)
        self.c.run = run
        given = lambda: next(a for a in procs[-1][1] if a.startswith("--dhcp-option=6"))
        self.c._dns = lambda: ["192.168.1.1"]
        self.assertTrue(self.c.nat(True))
        self.assertEqual(self.c.ensure("nat"), self.b)                     # a device joins
        self.assertEqual((len(procs), given()), (1, "--dhcp-option=6,192.168.1.1"))     # nothing changed: the same server
        self.c._dns = lambda: ["192.168.7.1"]
        self.assertEqual(self.c.ensure("nat"), self.b)
        self.assertEqual((len(procs), given()), (2, "--dhcp-option=6,192.168.7.1"))
        self.assertIsNotNone(procs[0][0].poll())                           # the first one ended: never two on one bridge
        self.assertIn("ip daddr { 192.168.7.1, 192.168.1.1 }", tables[-1])  # the leases given before still name the old one
        self.c._dns = lambda: []                                           # no resolver at this moment: the ones it has stay
        self.assertEqual(self.c.ensure("nat"), self.b)
        self.assertIn("192.168.7.1", given())
        self.assertEqual(self.c._state()[self.b]["dns"], ["192.168.7.1", "192.168.1.1"])

    def test_the_masters_switch_never_set_makes_no_nat_at_a_device_start(self):
        """Audit 12-13, E2-01: a fresh main server, switch never touched (Maintenance: Off), no switch file: a device on
        the NAT cloud got the NAT (rules, address, DHCP). The master's start writes its switch (core.nat_at_start)."""
        self.assertTrue(self.c._nat_on())                                  # no file: a member never told keeps NAT on use
        calls, ns = [], {"settings": {}, "nat_set": lambda *a: calls.append(("set", a)), "print": print,
                         "_nat_cloud": lambda: self.c}
        src = open(os.path.join(HERE, "..", "..", "core.py"), encoding="utf-8").read()
        import ast
        fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "nat_at_start")
        exec(compile(ast.Module([fn], []), "core.py", "exec"), ns)
        ns["nat_at_start"]()
        self.assertFalse(self.c._nat_on())
        self.assertEqual(self.cmds(), [])                                  # nothing that runs is changed by it
        self.assertEqual(self.c.ensure("nat"), self.b)
        start = self.cmds()
        self.assertFalse([x for x in start if x.startswith(("iptables -w -t nat -I", "iptables -w -t filter -I", "ip addr add")) or "dnsmasq" in x], start)
        ns["settings"].update(natcloud=True)
        ns["nat_at_start"]()
        self.assertEqual(calls, [("set", (True, True))])                   # on: brought back as before

    def test_switched_off_with_nobody_on_it_goes_and_on_stays(self):
        os.remove(os.path.join(self.sysfs, self.b, "brif", "nt0123456701"))
        self.c.nat(True)
        self.assertEqual(self.c.release_unused(), [])                      # on: the NAT cloud stays unused
        self.cmds()
        self.c.nat(False)
        self.assertIn(f"ip link del dev {self.b}", self.cmds())
        with open(f"{self.tmp}/nat.json") as f:
            self.assertEqual(json.load(f), {"block_lan": True, "enabled": False})


class MemberNat(unittest.TestCase):
    """A member follows the server's NAT switch, heard at every heartbeat (re-audit 12-14, E2-01: no member was ever told,
    and one makes NAT at the first device that uses it, whatever the switch said)."""

    tearDown, cmds = NatSwitch.tearDown, NatSwitch.cmds

    def setUp(self):
        NatSwitch.setUp(self)
        self.c = self.clouds(self.run)

    def clouds(self, run):
        """An agent's clouds over this machine's files, as at its start."""
        c = outside.Clouds(run, sysfs=self.sysfs, state_dir=self.tmp, settings=f"{self.tmp}/nat.json", lease_dir=self.tmp, run_dir=self.tmp)
        c.fw, c.pid_wait_s = "iptables", 0                                 # no DHCP server starts here: nothing to wait for
        return c

    def passes(self, n=1):
        """The agent's passes, half a minute apart."""
        for _ in range(n):
            self.c._followed = -1e9
            self.c.release_unused()
        return self.cmds()

    NATTED = ("iptables -w -t nat -I", "iptables -w -t filter -I", "ip addr add")

    def test_off_before_a_start_gives_the_device_a_bridge_and_no_nat(self):
        self.assertTrue(self.c.told(False))
        self.assertEqual(self.c.ensure("nat"), self.b)
        cmds = self.cmds() + self.passes(2)
        self.assertFalse([x for x in cmds if x.startswith(self.NATTED) or "dnsmasq" in x], cmds)

    def test_a_running_nat_follows_the_switch_both_ways_and_is_then_left_alone(self):
        self.c.told(True)
        self.assertEqual(self.c.ensure("nat"), self.b)
        self.assertEqual([x for x in self.cmds() + self.passes() if " -D " in x], [])
        self.assertTrue(self.c.told(False))
        self.assertEqual(self.cmds(), [])                                  # the heartbeat itself changes nothing that runs
        off = self.passes()
        self.assertIn(f"iptables -w -t nat -D POSTROUTING -s {outside.NAT_NET} ! -d {outside.NAT_NET} -j MASQUERADE", off)
        self.assertIn(f"ip addr del {outside.NAT_GW}/24 dev {self.b}", off)
        self.assertNotIn(f"ip link del dev {self.b}", off)                 # the devices keep their cables
        self.assertEqual([x for x in self.passes(2) if x.startswith(("iptables", "ip addr"))], [])
        self.c.told(True)
        self.assertIn(f"ip addr add {outside.NAT_GW}/24 dev {self.b}", self.passes())
        self.assertEqual([x for x in self.passes(2) if x.startswith(("iptables", "ip addr"))], [])

    def test_reaching_the_lan_follows_too(self):
        self.c.told(True)
        self.c.ensure("nat")
        self.assertTrue(self.c._state()[self.b]["block_lan"])
        self.cmds()
        self.c.told(True, block_lan=False)
        self.assertTrue(self.passes())
        self.assertFalse(self.c._state()[self.b]["block_lan"])

    def test_no_rule_stays_when_a_device_starts_between_the_word_and_the_pass(self):
        """Readers 12-15, T1: that start wrote the new word over the one the rules were made with: the LAN stayed closed, and
        those rules stayed on the machine after the last device and the agent were gone. The same for a resolver that
        changed. `rules` = the machine's, kept as iptables does."""
        rules, real = [], self.c.run

        def run(cmd):
            if cmd[0] != "iptables":
                return real(cmd)
            op, r = cmd[4], [cmd[3], *cmd[5:]]
            if op == "-I":
                rules.append(r)
            elif r not in rules:
                return 1, "iptables: Bad rule (does a matching rule exist in that chain?)."
            elif op == "-D":
                rules.remove(r)
            return 0, ""
        port = f"{self.sysfs}/{self.b}/brif/nt0123456701"
        for first, second in ((True, True), (True, False)), ((True, True), (False, False)), ((True, False), (True, True)), \
                ((True, False), (False, True)):
            with self.subTest(first=first, second=second):
                self.c = self.clouds(run)
                self.c._dns = lambda: ["192.168.1.1"]
                self.c.told(*first)
                self.assertEqual(self.c.ensure("nat"), self.b)
                self.c.told(*second)
                self.c._dns = lambda: ["192.168.7.1"]
                self.assertEqual(self.c.ensure("nat"), self.b)             # another device starts before the next pass
                self.passes(2)
                self.assertEqual((bool(rules), any("REJECT" in r for r in rules)), (second[0], second == (True, True)))
                os.remove(port)                                            # the last device leaves
                self.passes(2)
                self.assertEqual(rules, [])
                os.makedirs(os.path.dirname(port), exist_ok=True)
                open(port, "w").close()
                os.makedirs(f"{self.sysfs}/{self.b}/bridge", exist_ok=True)

    def test_no_rule_stays_of_a_first_making_that_was_cut(self):
        """Readers 12-15, W7: killed while it was made the first time, then the word about the LAN changed and a device
        started: "made" was not written yet, so the old rules were written over, and stayed on the machine for good."""
        rules, real, left = [], self.c.run, [0]

        class Killed(BaseException):
            pass

        def run(cmd):
            left[0] -= 1
            if left[0] == 0:
                raise Killed
            if cmd[0] != "iptables":
                return real(cmd)
            op, r = cmd[4], [cmd[3], *cmd[5:]]
            if op == "-I":
                rules.append(r)
            elif r not in rules:
                return 1, "iptables: Bad rule (does a matching rule exist in that chain?)."
            elif op == "-D":
                rules.remove(r)
            return 0, ""
        port, cuts = f"{self.sysfs}/{self.b}/brif/nt0123456701", 0
        for k in range(1, 80):
            self.c, left[0] = self.clouds(run), k
            self.c.told(True, True)
            try:
                self.c.ensure("nat")
            except Killed:
                cuts += 1
            left[0] = 0
            self.c = self.clouds(run)                                      # the agent starts again
            self.c.told(True, False)
            self.c.ensure("nat")
            self.assertFalse([r for r in rules if "REJECT" in r], k)
            os.remove(port)
            self.passes(2)
            self.assertEqual(rules, [], k)
            os.makedirs(os.path.dirname(port), exist_ok=True)
            open(port, "w").close()
            os.makedirs(f"{self.sysfs}/{self.b}/bridge", exist_ok=True)
        self.assertGreater(cuts, 15)

    def test_a_change_cut_half_way_is_finished_by_a_later_pass(self):
        """Killed at any command of it: the agent that starts again (here, another Clouds over the same files) finishes it."""
        self.c.told(True)
        self.c.ensure("nat")
        self.c.told(False)
        self.cmds()
        real, cut = self.c.run, [0]

        class Killed(BaseException):
            pass

        def run(cmd):
            cut[0] -= 1
            if cut[0] == 0:
                raise Killed
            return real(cmd)
        for k in range(1, 200):
            c, cut[0] = self.clouds(run), k
            try:
                c.release_unused()
                break
            except Killed:
                pass
            self.cmds()
            c = self.clouds(real)
            c.release_unused()
            st = c._state()[self.b]
            self.assertFalse(st.get("made"), f"command {k}")
            self.assertEqual([x for x in self.run.calls if x[:3] == ["ip", "addr", "add"]], [])
            c.told(True); c._followed = -1e9; c.release_unused()           # on again for the next cut
            self.assertIs(c._state()[self.b]["made"], True, f"command {k}")
            c.told(False)
            self.cmds()
        self.assertGreater(k, 3)

    def test_on_is_made_on_use_and_let_go_never_kept_as_on_the_server(self):
        os.remove(os.path.join(self.sysfs, self.b, "brif", "nt0123456701"))
        self.c.told(True)
        self.assertFalse(self.c._nat_kept())
        self.c.ensure("nat")
        self.assertEqual(self.c.release_unused(), [self.b])

    def test_a_server_that_says_nothing_changes_nothing(self):
        import twinax_agent
        said = []

        class L:
            def clouds(self):
                return type("C", (), {"told": lambda s, on, block: said.append((on, block))})()
        with open(os.path.join(self.tmp, "id"), "w") as f:
            f.write("m1")
        a = twinax_agent.Agent(self.tmp, link=object(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {},
                             net=type("N", (), {"addrs": lambda s: []})())
        a.launcher, a.hold = L(), lambda reply: None
        for reply, want in (({}, []), ({"nat": None}, []), ({"nat": {"on": False, "block_lan": True}}, [(False, True)]),
                            ({"nat": {"on": True, "block_lan": False}}, [(True, False)])):
            said.clear()
            a.link = type("K", (), {"post": lambda s, p, b, r=reply: r})()
            a.heartbeat()
            self.assertEqual(said, want, reply)
        a.wall = lambda: 5000.0                                            # and how far the clocks are apart, for the age of a
        a.link = type("K", (), {"post": lambda s, p, b: {"now": 12200.0}})()      # device's own files (readers 12-15, W6)
        a.heartbeat()
        self.assertEqual(a.launcher.skew, -7200.0)


class CardCloud(unittest.TestCase):
    """A wired card's cloud: rebuilt when the card lost its filters, promiscuous mode by the kernel's count."""

    def setUp(self):
        self.n = outside.names("card:eno1")
        self.sysfs = fake_sysfs({"eno1": HOST["eno1"], self.n["bridge"]: {"type": 1, "bridge": True, "brif": [self.n["up"]]},
                                 self.n["peer"]: {"type": 1}, self.n["up"]: {"type": 1}})
        self.tmp = tempfile.mkdtemp()
        self.promisc = {"count": 1, "ours": False}                        # a capture (tcpdump) is running on the card
        self.filters = ""

        def host(cmd):
            if cmd[:6] == ["ip", "-d", "-o", "link", "show", "dev"]:
                return 0, f"2: eno1: <BROADCAST,MULTICAST,UP> mtu 1500 qdisc fq_codel state UP \\    link/ether aa:00:00:00:00:01 promiscuity {self.promisc['count']} minmtu 68"
            if cmd[:5] == ["ip", "link", "set", "dev", "eno1"] and cmd[5] == "promisc":
                want = cmd[6] == "on"
                if want != self.promisc["ours"]:
                    self.promisc.update(ours=want, count=self.promisc["count"] + (1 if want else -1))
                return 0, ""
            if cmd[:4] == ["tc", "filter", "show", "dev"]:
                return 0, self.filters
            return 0, ""
        self.host = router(None, {})
        self.run = lambda cmd: (self.host(cmd), host(cmd))[1]
        self.run.calls = self.host.calls
        self.c = outside.Clouds(self.run, sysfs=self.sysfs, state_dir=self.tmp, cards_of=lambda: [dict(CARD)])

    def tearDown(self):
        shutil.rmtree(self.sysfs)
        shutil.rmtree(self.tmp)

    def test_promiscuous_always_on_and_put_back_only_when_ours(self):
        self.assertEqual(self.c.ensure("card:eno1"), self.n["bridge"])
        self.assertIn(["ip", "link", "set", "dev", "eno1", "promisc", "on"], self.run.calls)   # never skipped for a capture
        self.assertEqual(self.promisc, {"count": 2, "ours": True})
        os.remove(os.path.join(self.sysfs, self.n["bridge"], "brif", self.n["up"]))
        self.c.release_unused()
        self.assertEqual(self.promisc, {"count": 1, "ours": False})       # the capture keeps its own
        self.promisc.update(count=1, ours=True)                            # set by the user (ip link set promisc on)
        self.run.calls.clear()
        os.makedirs(os.path.join(self.sysfs, self.n["bridge"], "brif"), exist_ok=True)
        self.c.ensure("card:eno1")
        self.c._save({})                                                   # (the record of the first cloud)
        self.c._remember(self.n["bridge"], kind="direct", card="eno1", promisc_raised=False)
        self.c.release_unused()
        self.assertEqual(self.promisc, {"count": 1, "ours": True})        # not ours: left on

    def test_a_cloud_that_only_bridges_is_trusted_by_firewalld_while_it_is_there(self):
        """Agy A-27: with Docker beside firewalld, frames between a device and the card, a host TAP or a UDP tunnel were
        rejected: only the routed clouds were in the trusted zone."""
        self.c.fw = "firewalld"
        zone = lambda b: [" ".join(x) for x in self.run.calls if x[0] == "firewall-cmd" and x[-1].endswith("=" + b)]
        relay = outside.names("tap:tap7")
        os.makedirs(os.path.join(self.sysfs, "tap7"))
        for f, v in HOST["tap7"].items():
            with open(os.path.join(self.sysfs, "tap7", f), "w") as fh:
                fh.write(str(v))
        self.c.spawn = lambda unit, argv: True
        for tag, b in (("card:eno1", self.n["bridge"]), ("tap:tap7", relay["bridge"])):
            self.run.calls.clear()
            self.assertEqual(self.c.ensure(tag), b)
            on = [f"firewall-cmd --zone=trusted --add-interface={b}", f"firewall-cmd --permanent --zone=trusted --add-interface={b}"]
            self.assertEqual(zone(b), on)
            self.assertEqual(self.c.ensure(tag), b)                        # the next device: no second look at the firewall
            self.assertEqual(zone(b), on)
            self.run.calls.clear()
            self.c._teardown(b, self.c._state()[b])
            self.assertEqual(zone(b), [x.replace("--add", "--remove") for x in on])
        self.c.fw = "iptables"
        self.run.calls.clear()
        self.c._save({})
        self.c.ensure("card:eno1")
        self.assertEqual(zone(self.n["bridge"]), [])

    def test_a_card_cloud_made_with_the_older_filters_is_made_again(self):
        """Audit 12-13, E2-16: a cloud made before the pause drop existed keeps no such filter unless made again."""
        self.c._remember(self.n["bridge"], id="card:eno1", kind="direct", card="eno1", made=True)
        self.filters = f"filter protocol all pref {outside.CARD_PREF + 1} matchall chain 0 handle 0x1 ... (Egress Mirror to device {self.n['peer']}) pipe"
        self.assertEqual(self.c.ensure("card:eno1"), self.n["bridge"])
        self.assertIn(["tc", "filter", "replace", "dev", self.n["peer"], "ingress", "pref", "2", "handle", "1", "flower",
                       "dst_mac", "01:80:c2:00:00:01", "action", "drop"], self.run.calls)
        self.assertEqual(self.c._state()[self.n["bridge"]]["made"], outside.DIRECT_MADE)

    def test_a_card_that_lost_its_filters_is_rebuilt(self):
        self.c._remember(self.n["bridge"], id="card:eno1", kind="direct", card="eno1", made=outside.DIRECT_MADE)
        self.filters = f"filter protocol all pref {outside.CARD_PREF + 1} matchall chain 0 handle 0x1 ... (Egress Mirror to device {self.n['peer']}) pipe"
        self.assertEqual(self.c.ensure("card:eno1"), self.n["bridge"])
        self.assertFalse([c for c in self.run.calls if c[:3] == ["tc", "filter", "replace"]])    # all there: nothing done
        self.filters = ""                                                  # a USB card probed again, a driver reloaded, a resume
        self.assertEqual(self.c.ensure("card:eno1"), self.n["bridge"])
        made = [c for c in self.run.calls if c[:3] == ["tc", "filter", "replace"] and c[4] == "eno1"]
        self.assertEqual(sorted((c[5], c[7]) for c in made), [("egress", "49101"), ("egress", "49102"), ("ingress", "49101"), ("ingress", "49102")])
        self.assertIn(["ip", "link", "set", "dev", "eno1", "promisc", "on"], self.run.calls)


class Leftovers(unittest.TestCase):
    def test_firewalld_bindings_of_clouds_that_are_gone_are_removed_at_start(self):
        sysfs = fake_sysfs({"nc0000000a": {"type": 1, "bridge": True}})
        try:
            run = router(None, {"firewall-cmd --state": (0, "running"),
                                "firewall-cmd --permanent --zone=trusted --list-interfaces": (0, "nc0000000a nc0000000b eno1 nc0000000c\n"),
                                "firewall-cmd --zone=trusted --list-interfaces": (0, "nc0000000a nc0000000b\n")})
            c = outside.Clouds(run, sysfs=sysfs, state_dir="/nonexistent")
            self.assertEqual(c.forget_stale(), ["nc0000000b", "nc0000000c"])
            removed = [" ".join(x) for x in run.calls if any(a.startswith("--remove-interface") for a in x)]
            self.assertEqual(sorted(removed), ["firewall-cmd --permanent --zone=trusted --remove-interface=nc0000000b",
                                               "firewall-cmd --permanent --zone=trusted --remove-interface=nc0000000c",
                                               "firewall-cmd --zone=trusted --remove-interface=nc0000000b"])
            self.assertEqual(outside.Clouds(router(None, {"firewall-cmd": (252, "not running")}), sysfs=sysfs).forget_stale(), [])
        finally:
            shutil.rmtree(sysfs)

    def test_the_record_is_never_lost_between_two_processes(self):
        """The agent and the master's NAT switch (core) both write clouds.json: each change is read, made and written
        under one flock, so two writers at once lose nothing."""
        tmp = tempfile.mkdtemp()
        try:
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import outside\n"
                    "c = outside.Clouds(lambda cmd: (0, ''), sysfs='/nonexistent', state_dir=sys.argv[2])\n"
                    "for i in range(150): c._remember('nc%08x' % (int(sys.argv[3]) * 1000 + i), kind='private')\n")
            ps = [subprocess.Popen([sys.executable, "-c", code, AGENT, tmp, str(k)], stderr=subprocess.PIPE) for k in (1, 2, 3)]
            errs = [p.communicate(timeout=60)[1] for p in ps]
            self.assertEqual([p.returncode for p in ps], [0, 0, 0], errs)
            self.assertEqual(len(outside.Clouds(lambda cmd: (0, ""), state_dir=tmp)._state()), 450)
        finally:
            shutil.rmtree(tmp)


CARD = {"iface": "eno1", "kind": "wired", "mac": "aa:00:00:00:00:01", "bridge": None, "default": True, "index": 0}


class HostNets(unittest.TestCase):
    """The master's side of contract C6: hostnets.list / map_legacy / picker."""

    def setUp(self):
        import hostnets
        self.h = hostnets
        self.sysfs = fake_sysfs(HOST)
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.sysfs)
        shutil.rmtree(self.tmp)

    def test_one_entry_per_card_then_nat_then_private_networks_in_use(self):
        state = os.path.join(self.tmp, "clouds.json")
        os.makedirs(os.path.join(self.sysfs, "nc0000000a"))
        with open(state, "w") as f:
            json.dump({"nc0000000a": {"id": "private:4", "kind": "private", "net": "172.29.134.0/24"},
                       "nc0000000b": {"id": "private:5", "kind": "private", "net": "172.29.135.0/24"},    # its bridge is gone
                       "nc0000000c": {"id": "card:eno1", "kind": "direct"}}, f)
        got = self.h.list(self.sysfs, router("eno1"), addr=lambda: {"eno1": ["192.168.1.5/24"]}, state=state)
        self.assertEqual([(r["id"], r["name"], r["kind"], r["method"], r.get("legacy")) for r in got],
                         [("card:eno1", "LAN (eno1)", "wired", "direct", "pnet0"),
                          ("card:bond0", "LAN (bond0)", "wired", "direct", "pnet1"),
                          ("card:enp3s0", "LAN (enp3s0)", "wired", "bridge", "pnet2"),
                          ("card:wlp2s0", "Wi-Fi (wlp2s0)", "wifi", "shared-mac", "pnet3"),
                          ("nat", "NAT to the internet", "nat", "nat", "pnet9"),
                          ("private:4", "Private network 4", "private", "private", None)])
        self.assertIn("192.168.1.5/24", got[0]["detail"])
        self.assertIn("172.29.134.1", got[-1]["detail"])
        self.assertIn("the labs using it on this machine", got[-1]["detail"])               # shared by them (re-audit 12-14, E2-N7)
        self.assertNotIn("this lab", got[-1]["detail"])
        self.assertTrue(all(r["usable"] for r in got))

    def test_map_legacy_and_the_editors_list(self):
        self.assertEqual([self.h.map_legacy(n, self.sysfs, router("eno1")) for n in (0, 3, 4, 9)],
                         ["card:eno1", "private:3", "private:4", "nat"])
        addrs = json.dumps([{"ifname": "bond0", "addr_info": [{"local": "10.1.0.2", "prefixlen": 24}]}])
        run = router("eno1", {"ip -j -4 addr": (0, addrs)})
        path = os.path.join(self.tmp, "engine", "clouds.json")
        table = self.h.legacy_table(path, self.sysfs, run)
        self.assertEqual(table, {"pnet1": "lan:10.1.0.0-24", "pnet2": "card:enp3s0", "pnet3": "card:wlp2s0"})
        rows = self.h.picker(self.sysfs, addr=lambda: {}, run=run, table=table)
        self.assertEqual([r["id"] for r in rows], [f"pnet{n}" for n in range(10)])          # what labs store, unchanged
        self.assertEqual([r["label"] for r in rows][:5], ["LAN (eno1)", "LAN (bond0), 10.1.0.0/24", "LAN (enp3s0)", "Wi-Fi (wlp2s0)", "Private network 4"])
        # audit 12-08, M80: fixed once; a new default route (or card) reorders the cards, never the Clouds
        self.assertEqual(self.h.legacy_table(path, self.sysfs, router("wlp2s0", {"ip -j -4 addr": (0, addrs)})), table)
        rows = self.h.picker(self.sysfs, addr=lambda: {}, run=router("wlp2s0"), table=table)
        self.assertEqual((rows[1]["label"], rows[1]["usable"]), ("Network 10.1.0.0/24", False))   # that LAN is gone here
        self.assertEqual(rows[9]["label"], "NAT to the internet")
        off = self.h.picker(self.sysfs, addr=lambda: {}, run=router("wlp2s0"), table=table, nat_on=False)[9]     # Duet F-102
        self.assertEqual(off["detail"], "switched off: an administrator turns it on under Tools, NAT cloud")
        self.assertNotIn("pnet", " ".join(r["label"] for r in rows))                         # no EVE name shown
        eve = fake_sysfs({"pnet0": {"type": 1, "bridge": True, "brif": ["eth0"]}})
        try:
            self.assertEqual(self.h.picker(eve, addr=lambda: {}), self.h.networks(eve, addr=lambda: {}))   # EVE's: as today
        finally:
            shutil.rmtree(eve)


def _userns():
    try:
        return subprocess.run(["unshare", "-Urnm", "sh", "-c", "mount -t sysfs sysfs /sys && ip link add t0 type dummy && "
                               "tc qdisc add dev t0 clsact"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


USERNS = _userns()


@unittest.skipUnless(USERNS, "needs unprivileged user namespaces (root: sudo unshare -rnm, see the L8 report)")
class Kernel(unittest.TestCase):
    """The real kernel's data path, each scenario in a network namespace of its own."""

    def scenario(self, name, *args, fw="iptables", need=()):
        for tool in need:
            if not shutil.which(tool):
                self.skipTest(f"{tool} is not installed")
        tmp = tempfile.mkdtemp()
        try:
            p = subprocess.run(["unshare", "-Urnm", sys.executable, "-I", os.path.join(HERE, "clouds_netns.py"), AGENT, name, tmp,
                                *map(str, args)], capture_output=True, text=True, timeout=60, env={**os.environ, "CLOUDS_FW": fw})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        return json.loads(p.stdout.strip().splitlines()[-1])

    def test_wired_card_devices_are_their_own_machines_and_the_host_stays_reachable(self):
        r = self.scenario("direct", need=("tc", "bridge"))
        self.assertEqual(r["flood_failed"], [])
        self.assertEqual((r["lan_to_dev"], r["dev_to_lan"], r["back_at_dev"]), (1, 1, 0))
        self.assertEqual(r["dev_to_lan_src"], "02:00:00:00:00:aa")                     # its own MAC on the LAN
        self.assertEqual((r["host_answers_device"], r["host_answer_mac"]), (1, "02:00:00:00:00:01"))
        self.assertTrue(r["device_udp_reaches_host"])
        self.assertEqual((r["host_answers_lan"], r["host_arp_reaches_device"], r["host_udp_reaches_device"]), (1, 1, 1))
        self.assertEqual((r["lacp_lan_to_dev"], r["lacp_dev_to_lan"]), (1, 1))      # a lab device bundles with a real switch
        self.assertEqual(r["pause_dev_to_lan"], 0)            # its pause frames never stop the real switch (audit 12-13, E2-16)
        self.assertEqual(r["dev_mac_learned_on"], ["dev0"])                             # never looped back to the uplink
        self.assertTrue(r["card_addr"])                                                 # the host's address never moved
        self.assertFalse(r["card_master"])
        self.assertEqual((r["promisc_before"], r["promisc_during"], r["promisc_after"]), (0, 256, 0))
        self.assertEqual(r["kept_while_used"], [])
        self.assertEqual(r["released"], [r["bridge"]])
        self.assertEqual((r["left_links"], r["left_card_filters"]), ([], ""))
        self.assertEqual(r["host_answers_lan_after"], 1)

    def test_a_capture_and_a_driver_reload_never_leave_devices_cut(self):
        r = self.scenario("capture", need=("tc", "bridge"))
        self.assertEqual((r["count_capture"], r["count_cloud"]), (1, 2))              # ours on top of the capture's
        self.assertEqual((r["before"], r["while_lost"]), (1, 0))
        self.assertEqual((r["again"], r["count_reloaded"], r["count_again"]), (r["released"][0], 1, 2))   # rebuilt, promisc again
        self.assertEqual(r["after"], 1)
        self.assertEqual((r["count_released"], r["count_end"]), (1, 0))               # ours put back, the capture's kept

    def test_lab_networks_carry_lacp_and_pause_on_a_stock_kernel(self):
        r = self.scenario("flood", need=("tc",))
        self.assertEqual(r["flood_failed"], [])
        if r["mask"] == "0xffff":
            self.skipTest("this kernel forwards every group address itself")
        self.assertEqual(r["refused"], [1, 2])
        once = {"1": 0, "2": 1, "3": 1}
        self.assertEqual(r["lacp"], once)
        self.assertEqual(r["bcast"], once)
        self.assertEqual(r["lldp"], once)                                               # the bridge's own: never twice
        self.assertEqual(r["lacp_with_p2_stopped"], {"1": 0, "2": 0, "3": 1})          # a stopped link still holds
        self.assertEqual(r["p1_filters_after"], 2)
        self.assertEqual(r["p1_flood_after_alone"], [])

    def test_private_network_reaches_the_host_only(self):
        for fw in ("iptables", "nftables"):
            r = self.scenario("private", fw=fw, need=(fw.replace("nftables", "nft"),))
            self.assertIn("inet 172.29.133.1/24", r["addr"])
            self.assertEqual(r["host_answers"], 1)
            if fw == "iptables":
                self.assertEqual(len(r["rules"]), 9)                 # forward both ways; input: DHCP, names, ping (E2-05); its own (E2-10)
            self.assertEqual((r["released"], r["rules_after"], r["left_links"]), ([r["bridge"]], [], []))

    def test_bridged_frames_pass_dockers_forward_drop(self):
        """E2-10 on the real kernel: FORWARD's policy DROP with bridge-nf-call-iptables on, as Docker leaves it. Needs the
        br_netfilter module loaded on the machine (Docker's hosts): skipped elsewhere."""
        if not os.path.exists("/proc/sys/net/bridge/bridge-nf-call-iptables"):
            self.skipTest("br_netfilter is not loaded on this machine")
        r = self.scenario("bridged", need=("iptables",))
        if r.get("skip"):
            self.skipTest(r["skip"])
        self.assertEqual((r["lab_before"], r["lab_after"]), (0, 1))                   # lost before, carried after
        self.assertEqual(r["private"], 1)                                             # a cloud's own rejects never stop them
        self.assertEqual((r["routed_to_private"], r["left"]), (0, []))                # routed traffic still meets its rules

    def test_nat_cloud_gives_dhcp_and_stays_until_switched_off(self):
        for fw in ("iptables", "nftables"):
            r = self.scenario("nat", fw=fw, need=("dnsmasq", fw.replace("nftables", "nft")))
            self.assertIn("inet 172.29.129.254/24", r["addr"])
            self.assertEqual(r["forward"], "1")
            self.assertTrue(r["dhcp_offer_ip"].startswith("172.29.129."), r)
            self.assertEqual(r["released"], [])                                         # the NAT cloud stays once made
            self.assertTrue(r["off"])
            self.assertEqual((r["left_links"], r["nat_rules_after"], r["dhcp_left"]), ([], [], None))
            self.assertEqual((r["forward_before"], r["forward_after"]), ("0", "0"))   # put back as it was (B10)
            if fw == "iptables":
                self.assertEqual(len(r["nat_rules"]), 1)
                self.assertEqual(r["filter_rules"], 10)

    def test_wifi_card_devices_share_its_mac(self):
        for fw in ("iptables", "nftables"):
            r = self.scenario("wifi", fw=fw, need=("dnsmasq", fw.replace("nftables", "nft")))
            self.assertEqual(r["lan_saw"], "198.51.100.1 DEV-TO-LAN")                  # routed out of the card
            self.assertEqual(r["reply_at_device"], 1)
            self.assertEqual(r["macs_sent_by_host_on_wifi"], "020000000077")            # only the card's own MAC on the air
            self.assertEqual((r["released"], r["masq_after"], r["left_links"]), ([r["bridge"]], [], []))
            if fw == "nftables":
                self.assertIn('oifname "wl0" masquerade', r["nft"])
                self.assertEqual(r["nft_after"], "")

    def test_udp_tunnel_port_one_frame_per_datagram(self):
        s1, s2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s1.bind(("127.0.0.1", 0))
        s2.bind(("127.0.0.1", 0))
        ports = s1.getsockname()[1], s2.getsockname()[1]                              # free numbers (the namespace has its own)
        s1.close()
        s2.close()
        r = self.scenario("udp", *ports)
        self.assertTrue(r["relay_tap_in_bridge"])
        self.assertTrue(r["frame_as_datagram"])
        self.assertEqual(r["datagram_as_frame"], 1)
        self.assertFalse(r["own_service_reached"])                                    # re-audit 12-14, E2-04
        self.assertEqual((len(r["released"]), r["relays_left"], r["left_links"]), (2, 0, []))
        self.assertIn(r["bridge"], r["released"])


if __name__ == "__main__":
    unittest.main()


class RelayWaits(unittest.TestCase):
    def test_a_busy_tap_or_a_failed_name_lookup_is_waited_out_not_the_end_of_the_relay(self):
        """Audit 12-08, M36: the relay exited on a tap another process still held or a name lookup that failed for a
        moment, and systemd's start limit then ended it for good. It now tries again every few seconds."""
        from unittest.mock import patch
        tries, slept = [], []

        def open_tap(name):
            tries.append(name)
            if len(tries) < 3:
                raise OSError(16, "Device or resource busy")
            r, w = os.pipe()                                                        # a tap's fd: closed by the relay
            self.addCleanup(os.close, w)
            return r
        polls = iter([False, True])
        with patch.object(outside, "_open_tap", open_tap), patch.object(outside, "_sleep", slept.append):
            outside.relay("br0", "mine0", ("tap", "host0"), run=lambda cmd: (0, ""), stop=lambda: tries and len(tries) >= 3 and next(polls),
                          state_dir=self.enterContext(__import__("tempfile").TemporaryDirectory()))   # never the real /run
        self.assertEqual(tries[:3], ["mine0", "mine0", "mine0"])
        self.assertEqual(slept, [outside.RELAY_RETRY_S, outside.RELAY_RETRY_S])
        with patch.object(outside, "_sleep", slept.append):                         # stopped while waiting: it ends
            with self.assertRaises(OSError):
                outside._until_ok(lambda: (_ for _ in ()).throw(socket.gaierror(-3, "Temporary failure in name resolution")),
                                  lambda: True, "the UDP peer")


class RelayTapGone(unittest.TestCase):
    def test_a_host_tap_that_goes_is_opened_again_without_a_busy_loop(self):
        """Final audit A-03: with its tap removed the relay read the dead descriptor without a pause (a whole core) and the
        cloud stayed dead after the tap was back."""
        import errno, tempfile
        from unittest.mock import patch
        mine, far = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        dead, dead_far = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        back, back_far = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        for s in (far, dead_far, back_far):
            self.addCleanup(s.close)
        fds = {"mine0": [mine.detach()], "host0": [dead.detach(), back.detach()]}
        gone, reads, slept, real = fds["host0"][0], [], [], os.read
        dead_far.send(b"x")

        def open_tap(name):
            return fds[name].pop(0)
        there = iter([OSError("no interface with this name"), 7])           # (no number: Python before 3.15) removed, then made again by its program

        def index(name):
            x = next(there)
            if isinstance(x, OSError):
                raise x
            return x
        said = []

        def read(fd, n):
            if fd == gone and not slept:
                reads.append(fd)
                raise OSError(errno.EBADFD, "File descriptor in bad state")
            return real(fd, n)
        looks = iter(range(9))
        def stop():
            n = next(looks)
            if n == 2:
                back_far.send(b"again")
            return n > 4
        with patch.object(outside, "_open_tap", open_tap), patch.object(outside, "_sleep", slept.append), patch.object(outside.os, "read", read), \
                patch.object(socket, "if_nametoindex", index), patch.object(outside, "_set_wait", lambda b, why, d=None: said.append(why)):
            outside.relay("br0", "mine0", ("tap", "host0"), run=lambda cmd: (0, ""), stop=stop, state_dir=self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual((len(reads), slept), (1, [outside.RELAY_RETRY_S]))
        self.assertIn("was removed", next(w for w in said if w))
        self.assertIsNone(said[-1])
        far.settimeout(2)
        self.assertEqual(far.recv(99), b"again")


class CloudWaitSaid(unittest.TestCase):
    """A relay waiting on its host tap (another program holds it) said only in the journal (12-10, lab d): its wait is a
    file its devices' report carries to the lab, gone once the tap is open or the relay stops."""
    def test_the_wait_is_said_while_it_lasts_and_gone_when_the_tap_opens(self):
        import tempfile
        from unittest.mock import patch
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        b = outside.names("tap:host0")["bridge"]
        tries, during = [], []

        def open_tap(name):
            tries.append(name)
            if name == "host0" and tries.count("host0") < 3:
                raise OSError(16, "Device or resource busy")
            r, w = os.pipe()
            self.addCleanup(os.close, w)
            return r
        polls = iter([True])
        with patch.object(outside, "_open_tap", open_tap), patch.object(outside, "_sleep", lambda s: during.append(outside.waits(d))):
            outside.relay(b, b + "r", ("tap", "host0"), run=lambda cmd: (0, ""), state_dir=d,
                          stop=lambda: tries.count("host0") >= 3 and next(polls))
        self.assertEqual(len(during), 2)
        self.assertIn("another program holds the host tap host0", during[0][b])
        self.assertEqual(outside.waits(d), {})                                      # open: the word is gone

    def test_only_cloud_bridges_are_read_and_a_stopped_relay_takes_its_word_away(self):
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        b = outside.names("udp:1:h:2")["bridge"]
        outside._set_wait(b, "x", d)
        outside._set_wait("eth0", "y", d)
        self.assertEqual(outside.waits(d), {b: "x"})
        outside._set_wait(b, None, d)
        self.assertEqual(outside.waits(d), {})


class NftMatchesIptables(unittest.TestCase):
    def test_every_cloud_kind_lets_the_lab_reach_dhcp_on_both_firewalls(self):
        """Audit 12-08, M36: the nftables rules of a NAT cloud open to the LAN had no DHCP rule, iptables' had one."""
        for kind, block in (("nat", True), ("nat", False)):
            ipt = outside.ipt_rules(kind, "nb1", "10.9.0.0/24", block_lan=block)
            nft = outside.nft_rules(kind, "nb1", "10.9.0.0/24", block_lan=block)
            self.assertTrue(any("67" in r for _, r in ipt), (kind, block))
            self.assertIn("udp dport 67 accept", nft, (kind, block))


class HostClosed(unittest.TestCase):
    """Audit 12-13, E2-05, E2-11, E2-15: what of the host a lab reaches, and a cloud never without its rules."""

    def test_a_private_network_reaches_dhcp_names_and_ping_of_the_host_and_nothing_else(self):
        ipt = outside.ipt_rules("private", "nc1", "172.29.131.0/24")
        self.assertNotIn(("filter", ["INPUT", "-i", "nc1", "-j", "ACCEPT"]), ipt)          # was: the whole host
        self.assertEqual(ipt[2], ("filter", ["INPUT", "-i", "nc1", "-j", "REJECT"]))        # inserted on top: checked last
        for port in ("67", "53"):
            self.assertTrue(any(port in r and r[-1] == "ACCEPT" for _, r in ipt), port)
        nft = outside.nft_rules("private", "nc1", "172.29.131.0/24")
        self.assertIn("udp dport 67 accept", nft)
        self.assertTrue(nft.split("chain input", 1)[1].rstrip().rstrip("}").rstrip().endswith('iifname "nc1" reject; }'))

    def test_a_cloud_table_is_replaced_in_one_transaction(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        calls = []
        def run(cmd, *a, **k):
            calls.append(cmd)
            if cmd[:2] == ["firewall-cmd", "--state"]:
                return 1, ""
            if cmd[:3] == ["iptables", "-w", "-S"]:
                return 1, ""
            return 0, ""
        c = outside.Clouds(run, state_dir=d)
        c.fw = "nftables"
        self.assertTrue(c._fw("add", "private", "nc1", "172.29.131.0/24"))
        self.assertNotIn(["nft", "delete", "table", "ip", "nc1"], calls)                   # never a moment without rules
        text = open(os.path.join(d, "nc1.nft")).read()
        self.assertTrue(text.startswith("table ip nc1 {}\ndelete table ip nc1\ntable ip nc1 {"), text)
        c._fw("del", "private", "nc1", "172.29.131.0/24")
        self.assertIn(["nft", "delete", "table", "ip", "nc1"], calls)
        c.fw = "iptables"                                                                    # one made by an older agent
        c._fw("del", "private", "nc1", "172.29.131.0/24")
        self.assertIn(["iptables", "-w", "-t", "filter", "-D", "INPUT", "-i", "nc1", "-j", "ACCEPT"], calls)

    def test_the_host_answers_no_arp_on_a_lab_networks_bridge(self):
        import linkend
        conf = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, conf, True)
        os.makedirs(os.path.join(conf, "nb7"))
        self.assertTrue(linkend.no_host_arp("nb7", conf))
        self.assertEqual(open(os.path.join(conf, "nb7", "arp_ignore")).read(), "8")
        self.assertFalse(linkend.no_host_arp("gone", conf))
        import net as netmod
        from unittest import mock
        seen = []
        with mock.patch.object(netmod.linkend, "no_ipv6", lambda *a: True), \
                mock.patch.object(netmod.linkend, "no_host_arp", lambda dev, *a: seen.append(dev) or True):
            n = netmod.Net(run=lambda cmd, *a, **k: (0, ""))
            n.ensure_bridge("nb9", existing=set())
            n.ensure_bridge("nb9", existing={"nb9"})                                       # an existing one is set too
        self.assertEqual(seen, ["nb9", "nb9"])


class BridgedFrames(unittest.TestCase):
    """Audit 12-13, E2-10: where br_netfilter is on (Docker), a frame bridged between two devices of one lab network or
    cloud passes FORWARD, whose policy Docker sets to DROP."""

    def proc(self, ipt, ip6t):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        if ipt is not None:
            os.makedirs(os.path.join(d, "net", "bridge"))
            for k, v in (("bridge-nf-call-iptables", ipt), ("bridge-nf-call-ip6tables", ip6t)):
                with open(os.path.join(d, "net", "bridge", k), "w") as f:
                    f.write(v + "\n")
        return d

    def test_accepted_where_the_kernel_filters_bridged_frames_once_and_taken_out_whole(self):
        calls, have = [], set()
        def run(cmd, *a, **k):
            if cmd[0] == "systemctl":
                return 0, "ActiveState=inactive"              # no firewalld here (its own test below)
            calls.append(cmd)
            key = (cmd[0], tuple(cmd[4:]))
            if cmd[3] == "-C":
                return (0 if key in have else 1), ""
            if cmd[3] == "-I":
                have.add(key)
            if cmd[3] == "-D":
                if key not in have:
                    return 1, "Bad rule"
                have.discard(key)
            return 0, ""
        self.assertEqual(outside.bridged_accept(run, self.proc(None, None)), 0)          # no br_netfilter: nothing run
        self.assertEqual(calls, [])
        p = self.proc("1", "0")
        self.assertEqual(outside.bridged_accept(run, p), 3)                               # iptables only: ip6tables is off
        # lab networks, clouds and the master's device web access bridge (review 12-14, item 1)
        self.assertEqual(sorted(" ".join(c[4:7]) for c in calls if c[3] == "-I"), ["FORWARD -i evm+", "FORWARD -i nb+", "FORWARD -i nc+"])
        self.assertTrue(all(c[0] == "iptables" and c[1:3] == ["-w", "2"] and "--physdev-is-bridged" in c for c in calls))  # bridged only;
        self.assertEqual(outside.bridged_accept(run, p), 0)                               # a held lock is never waited out
        self.assertEqual(outside.bridged_accept(run, p, remove=True), 3)
        self.assertEqual(have, set())
        calls.clear()
        self.assertEqual(outside.bridged_accept(lambda cmd, *a, **k: calls.append(cmd) or (127, "no iptables"), p), 0)
        self.assertEqual(len(calls), 8)                                                   # no tool: tried, nothing said

    def test_firewalld_trusts_lab_bridges_where_it_sees_bridged_frames(self):
        """Fedora VM 12-14: firewalld's forward chain rejected frames between two devices of one lab network (lab and web
        access bridges are in no zone); the clouds' bridges were already trusted. Review 12-14: permanent too (a firewalld
        reload dropped a runtime-only binding and cut every lab network until the next self-check)."""
        calls, zone = [], set()
        def run(cmd, *a, **k):
            if cmd[0] != "firewall-cmd":
                return 0, ""
            calls.append(cmd[1:])
            if cmd[1] == "--state":
                return 0, "running"
            perm, op = cmd[1] == "--permanent", cmd[-1]
            i = op.split("=", 1)[1]
            if op.startswith("--query-interface"):
                return (0 if (perm, i) in zone else 1), ""
            (zone.add if op.startswith("--add") else zone.discard)((perm, i))
            return 0, ""
        self.assertEqual(outside.bridged_accept(run, self.proc("0", "0")), 0)              # no bridged filtering: firewalld
        self.assertEqual(calls, [])                                                       # not even asked (a minute's start)
        p = self.proc("1", "0")
        outside.bridged_accept(run, p)
        self.assertEqual(zone, {(perm, i) for perm in (False, True) for i in ("nb+", "evm+")})
        calls.clear()
        outside.bridged_accept(run, p)
        self.assertFalse([c for c in calls if c[-1].startswith("--add")])                # once
        outside.bridged_accept(run, self.proc("0", "0"), remove=True)                     # removal even where it is moot now
        self.assertEqual(zone, set())

    def test_every_cloud_accepts_its_own_bridged_frames_before_its_rejects(self):
        for kind, kw in (("nat", {"block_lan": True}), ("nat", {"block_lan": False}), ("private", {}), ("shared-mac", {"out_if": "wl0"})):
            ipt = outside.ipt_rules(kind, "nc1", "172.29.131.0/24", **kw)
            self.assertEqual(ipt[-1], ("filter", ["FORWARD", "-i", "nc1", "-o", "nc1", "-j", "ACCEPT"]), kind)   # inserted last
            fwd = [l for l in outside.nft_rules(kind, "nc1", "172.29.131.0/24", **kw).splitlines() if "chain forward" in l]
            for l in fwd:
                self.assertLess(l.index('iifname "nc1" oifname "nc1" accept'), l.index("reject"), kind)
        self.assertEqual(outside.ipt_rules("tap", "nc1", "n"), [])

    def test_the_agent_puts_them_back_every_minute_off_its_main_loop(self):
        """Review 12-14, item 2: an iptables waiting on its lock held the heartbeats back (a member then seen lost)."""
        import threading, twinax_agent
        from unittest import mock
        seen, gate = [], threading.Event()
        def slow(run, *a, **k):
            seen.append(run)
            gate.wait(10)
        with mock.patch.object(twinax_agent.netmod.outside, "bridged_accept", slow):
            a = twinax_agent.Agent.__new__(twinax_agent.Agent)
            a.sh, a.results, a.fec_k, a.skew, a.d = "SH", [], {}, 0, tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, a.d, True)
            a.fec_policy, a.wall, a.bridged_lock = None, lambda: 0, threading.Lock()
            with mock.patch.object(twinax_agent.caps, "_safe", lambda f: None):
                a.selfcheck()                                   # returns while the check still waits
                a.selfcheck()                                   # a minute later, the first still running: none more
            gate.set()
            for _ in range(100):
                if not a.bridged_lock.locked():
                    break
                threading.Event().wait(0.02)
        self.assertEqual(seen, ["SH"])
        self.assertFalse(a.bridged_lock.locked())
        class NoThread:                                         # no thread to be had: the lock is free again, notes still come
            def __init__(self, *a, **k):
                pass
            def start(self):
                raise RuntimeError("can't start new thread")
        with mock.patch.object(twinax_agent.threading, "Thread", NoThread), mock.patch.object(twinax_agent.caps, "_safe", lambda f: None):
            self.assertIsInstance(a.selfcheck(), list)
        self.assertFalse(a.bridged_lock.locked())

    def test_a_removal_takes_them_out_first_whatever_fails_after(self):
        """Review 12-14, item 3: they were the last step of the clouds' cleanup, skipped when it failed or ran out of time."""
        import io, contextlib, subprocess as sp, twinax_agent, reserve, l6f_ovsnet
        from unittest import mock
        calls = []
        class Broken:
            def __init__(self, *a, **k):
                raise RuntimeError("clouds cannot be read")
        with mock.patch.object(twinax_agent.subprocess, "run", lambda *a, **k: sp.CompletedProcess(a, 0, "", "")), \
             mock.patch.object(twinax_agent.host, "console_survival", lambda m: None), mock.patch.object(twinax_agent.mptcp, "remove", lambda *a: None), \
             mock.patch.object(twinax_agent.netmod, "Net", lambda *a: type("N", (), {"sweep": lambda self, keep: []})()), \
             mock.patch.object(twinax_agent.host, "untune", lambda p: []), mock.patch.object(twinax_agent.host, "firewall_close", lambda p: None), \
             mock.patch.object(twinax_agent, "_restore_load", lambda: {}), mock.patch.object(reserve, "undo", lambda **k: None), \
             mock.patch.object(outside, "Clouds", Broken), mock.patch.object(l6f_ovsnet, "sweep", lambda *a: []), \
             mock.patch.object(outside, "bridged_accept", lambda run, remove=False: calls.append(remove) or 3), \
             mock.patch.object(outside, "managers_leave", lambda run, remove=False: calls.append(("managers", remove)) or []), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(twinax_agent.main(["cleanup"]), 0)
        self.assertEqual(calls, [True, ("managers", True)])
        self.assertIn("clouds not all removed", err.getvalue())


class DefaultRoute(unittest.TestCase):
    """Audit 12-14, E2:LIVE-08: the default route moved to a VLAN interface; Cloud0 stayed offered for up to 10 minutes and a
    device started on it with its port unplugged, said in the agent's log only."""

    def table(self, rows):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "route")
        with open(p, "w") as f:
            f.write("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n" +
                    "".join(f"{i}\t{dst}\t0185A8C0\t{fl}\t0\t0\t{m}\t{mask}\t0\t0\t0\n" for i, dst, fl, m, mask in rows))
        return p

    def test_the_lowest_metric_default_that_is_up(self):
        p = self.table([("enp1s0", "0085A8C0", "0001", 100, "00FFFFFF"), ("nc0815f3f2u", "00000000", "0003", 1068, "00000000"),
                        ("enp1s0.10", "00000000", "0003", 100, "00000000"), ("wlo1", "00000000", "0002", 1, "00000000")])
        self.assertEqual(outside.default_iface(p), "enp1s0.10")               # wlo1's is not up; nc...u's metric is higher
        self.assertIsNone(outside.default_iface(self.table([("enp1s0", "0085A8C0", "0001", 100, "00FFFFFF")])))
        self.assertIsNone(outside.default_iface("/nonexistent/route"))

    def test_a_vlan_default_offers_no_cloud0_and_the_refusal_says_why(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "enp1s0", "device"))
        for k, v in (("type", "1"), ("address", "52:54:00:00:00:01")):
            open(os.path.join(d, "enp1s0", k), "w").write(v)
        os.makedirs(os.path.join(d, "enp1s0.10"))
        open(os.path.join(d, "enp1s0.10", "type"), "w").write("1")
        run = lambda cmd, *a, **k: (0, "default via 10.10.0.1 dev enp1s0.10") if cmd[:2] == ["ip", "-4"] and "route" in cmd else (1, "")
        rows = outside.offered(os.path.join(d, "none.conf"), run, d)
        self.assertEqual(outside.offers({"outside": rows}, [outside.DEFAULT]), [])
        import autoplace
        self.assertIn("Cloud0 (its default route leaves by no network card)", autoplace._said([outside.DEFAULT]))


class NetworkManagers(unittest.TestCase):
    """Audit 12-14, E2:LIVE-07: dhcpcd took a cloud's veth ends (a LAN lease and a default route on them); systemd-networkd
    with a catch-all .network started DHCP on every lab tap and cloud bridge."""

    def root(self, systemd=True, dhcpcd="hostname\ndenyinterfaces wg0\npersistent\n"):
        r = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, r, True)
        if systemd:
            os.makedirs(os.path.join(r, "run/systemd/system"))
        if dhcpcd is not None:
            os.makedirs(os.path.join(r, "etc"))
            with open(os.path.join(r, "etc/dhcpcd.conf"), "w") as f:
                f.write(dhcpcd)
        return r

    def test_both_told_once_reloaded_and_taken_back_whole(self):
        r, calls = self.root(), []
        run = lambda cmd, *a, **k: calls.append(cmd) or (0, "")
        self.assertEqual(outside.managers_leave(run, r), ["networkd", "dhcpcd"])
        self.assertIn(["networkctl", "reload"], calls)
        self.assertNotIn(["dhcpcd", "-n"], calls)                 # no manager socket: a per-interface dhcpcd is never asked
        os.makedirs(os.path.join(r, "run/dhcpcd")); open(os.path.join(r, "run/dhcpcd/sock"), "w").close()
        open(os.path.join(r, "etc/dhcpcd.conf"), "w").write("hostname\ndenyinterfaces wg0\npersistent\n")
        calls.clear()
        self.assertEqual(outside.managers_leave(run, r), ["dhcpcd"])          # networkd's file already there: not rewritten
        self.assertIn(["dhcpcd", "-n"], calls)                    # the manager re-reads its file
        nd = open(os.path.join(r, "run/systemd/network/00-twinax.network")).read()
        self.assertIn("Unmanaged=yes", nd)
        dc = open(os.path.join(r, "etc/dhcpcd.conf")).read()
        self.assertTrue(dc.startswith("hostname\ndenyinterfaces wg0\npersistent\n"))     # the admin's own lines stay
        self.assertEqual(dc.count("denyinterfaces nb[0-9]*"), 1)
        calls.clear()
        self.assertEqual(outside.managers_leave(run, r), [])                             # a minute later: nothing to do
        self.assertEqual(calls, [])
        self.assertEqual(outside.managers_leave(run, r, remove=True), ["networkd", "dhcpcd"])
        self.assertFalse(os.path.exists(os.path.join(r, "run/systemd/network/00-twinax.network")))
        self.assertEqual(open(os.path.join(r, "etc/dhcpcd.conf")).read(), "hostname\ndenyinterfaces wg0\npersistent\n")

    def test_nothing_where_neither_runs_and_nothing_reloaded_that_does_not_run(self):
        calls = []
        self.assertEqual(outside.managers_leave(lambda cmd, *a, **k: calls.append(cmd) or (0, ""), self.root(False, None)), [])
        self.assertEqual(calls, [])
        r, calls = self.root(), []
        self.assertEqual(outside.managers_leave(lambda cmd, *a, **k: calls.append(cmd) or (1, ""), r), ["networkd", "dhcpcd"])
        self.assertNotIn(["networkctl", "reload"], calls)                                # networkd off, dhcpcd not running
        self.assertNotIn(["dhcpcd", "-n"], calls)

    def test_the_deny_list_stands_before_the_first_section(self):
        """Round 3, E2-N5: dhcpcd reads no deny list after an `interface`, `ssid` or `profile` line (its if-options.c, case
        'Z'): at the end of a file with a static stanza ours did nothing. One written there before is moved; all taken back."""
        head = "hostname\n# the uplink\n"
        for part in ("interface eth0\nstatic ip_address=192.0.2.5/24\n", "  ssid home\n  static routers=192.0.2.1\n\n", "profile p\nnoarp"):
            for was in (head + part, part):
                with self.subTest(was):
                    r = self.root(dhcpcd=was)
                    read = lambda: open(os.path.join(r, "etc/dhcpcd.conf")).read()
                    run = lambda *a, **k: (0, "")
                    self.assertIn("dhcpcd", outside.managers_leave(run, r))
                    rows = read().split("\n")
                    self.assertLess(next(i for i, l in enumerate(rows) if l.startswith("denyinterfaces nb")), rows.index(part.split("\n")[0]))
                    self.assertEqual(outside.managers_leave(run, r), [])
                    outside.managers_leave(run, r, remove=True)
                    self.assertEqual(read().rstrip("\n"), was.rstrip("\n"))
                    block = rows[rows.index(outside._DHCPCD_MARK[0]):rows.index(outside._DHCPCD_MARK[1]) + 1]
                    with open(os.path.join(r, "etc/dhcpcd.conf"), "w") as f:      # as the version before wrote it, at the end
                        f.write(was.rstrip("\n") + "\n\n" + "\n".join(block) + "\n")
                    self.assertIn("dhcpcd", outside.managers_leave(run, r))
                    self.assertLess(read().index("denyinterfaces nb"), read().index(part.split("\n")[0]))
                    self.assertEqual(read().count("denyinterfaces nb"), 1)
                    with open(os.path.join(r, "etc/dhcpcd.conf"), "w") as f:      # its end mark lost: only our lines go
                        f.write("\n".join(block[:-1]) + "\n" + part)
                    outside.managers_leave(run, r, remove=True)
                    self.assertEqual(read().rstrip("\n"), part.rstrip("\n"))
        r = self.root(dhcpcd="option \\\ninterface mtu\npersistent\n")          # a line that only continues the one before
        outside.managers_leave(lambda *a, **k: (0, ""), r)
        self.assertTrue(open(os.path.join(r, "etc/dhcpcd.conf")).read().startswith("option \\\ninterface mtu\npersistent\n"))

    def test_a_half_written_block_and_a_linked_file(self):
        r = self.root(dhcpcd="hostname\n\n# twinax lab: its own interfaces (the agent adds this and removes it with the package)\n"
                             "denyinterfaces nb[0-9]*\n")
        os.rename(os.path.join(r, "etc/dhcpcd.conf"), os.path.join(r, "etc/real.conf"))
        os.symlink("real.conf", os.path.join(r, "etc/dhcpcd.conf"))
        outside.managers_leave(lambda *a, **k: (0, ""), r, remove=True)
        self.assertTrue(os.path.islink(os.path.join(r, "etc/dhcpcd.conf")))
        self.assertEqual(open(os.path.join(r, "etc/real.conf")).read(), "hostname\n")

    def test_the_names_cover_every_link_we_make_and_no_card(self):
        import fnmatch, twinaxnames, l6f_ovsnet
        ours = [*outside.names("nat").values(), *outside.names("card:eno1").values(), twinaxnames.tap("9f005d36", 3, 1),
                twinaxnames.bridge(4097), twinaxnames.vxlan(4097), "ny4097_1a2b", "nt12_3", *l6f_ovsnet.uplink_names(4097), "no4097",
                "evma1b2c3", "evha1b2c3", "ega1b2c3", "evpbrowser0"]
        hit = lambda n: any(fnmatch.fnmatchcase(n, g) for g in twinaxnames.HOST_GLOBS)
        self.assertEqual([n for n in ours if not hit(n)], [])
        self.assertEqual([n for n in ("eno1", "enp1s0", "eth0", "wlo1", "wlan0", "wlp2s0", "br0", "bond0", "eno1.10", "docker0",
                                      "virbr0", "vnet0", "tap0", "wg0", "tailscale0", "lo", "veth1a2b", "ens18", "nm-bridge")
                          if hit(n)], [])

    def test_a_file_that_is_not_text_is_left_as_it_is(self):
        r = self.root()
        with open(os.path.join(r, "etc/dhcpcd.conf"), "wb") as f:
            f.write(b"\xff\xfe bad")
        self.assertEqual(outside.managers_leave(lambda *a, **k: (0, ""), r), ["networkd"])
        self.assertEqual(open(os.path.join(r, "etc/dhcpcd.conf"), "rb").read(), b"\xff\xfe bad")

    def test_never_the_hosts_files_but_as_root(self):
        if os.geteuid() == 0:
            self.skipTest("run as root")
        self.assertEqual(outside.managers_leave(lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran"))), [])

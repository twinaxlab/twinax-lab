import os, sys, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.LABS = "/unused"
fake_core.EXTRA_ROUTES = {}


class Fail(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


fake_core.Fail = Fail
fake_core.need_lab = lambda user: user["lab"]
with patch.dict(sys.modules, {"core": fake_core}):
    import day0


def node(nid, name, template, ifaces, **kw):
    return {"id": nid, "name": name, "template": template, "type": kw.get("type", "qemu"), "image": kw.get("image", ""),
            "interfaces": {i: {"name": n, "type": "ethernet", "network_id": net} for i, (n, net) in ifaces.items()}}


def cable(nid, hidden=True):
    return {"id": nid, "name": f"Net{nid}", "visibility": 0 if hidden else 1}


def lab(nodes, networks):
    return {"nodes": {n["id"]: n for n in nodes}, "networks": {n["id"]: n for n in networks}}


# R1 -- R2 cable, plus R1 -- SW -- PC1, PC2 (LAN)
def sample():
    return lab([
        node(1, "R1", "vios", {0: ("GigabitEthernet0/0", 1), 1: ("GigabitEthernet0/1", 2)}),
        node(2, "R2", "veos", {0: ("eth1", 1)}),
        node(3, "SW", "viosl2", {0: ("GigabitEthernet0/0", 2), 1: ("GigabitEthernet0/1", 3), 2: ("GigabitEthernet0/2", 4)}),
        node(4, "PC1", "vpcs", {0: ("eth0", 3)}, type="vpcs"),
        node(5, "PC2", "linux", {0: ("eth0", 4)}, type="docker"),
    ], [cable(1), cable(2), cable(3), cable(4)])


class Addressing(unittest.TestCase):
    def run_plan(self, view=None, **kw):
        return day0.plan(view or sample(), addressing=True, **kw)

    def ips(self, res):
        return {(r["device"], r["port"]): r["ip"] for r in res["rows"]}

    def test_cable_and_lan_numbering(self):
        ips = self.ips(self.run_plan())
        self.assertEqual(ips[("R1", "GigabitEthernet0/0")], "10.255.0.1/30")
        self.assertEqual(ips[("R2", "Ethernet1")], "10.255.0.2/30")
        self.assertEqual(ips[("R1", "GigabitEthernet0/1")], "10.10.0.1/24")
        self.assertEqual(ips[("PC1", "eth0")], "10.10.0.2/24")
        self.assertEqual(ips[("PC2", "eth0")], "10.10.0.3/24")
        self.assertNotIn(("SW", "GigabitEthernet0/0"), {k for k, v in ips.items() if v})

    def test_hosts_get_gateway_of_first_router(self):
        rows = {r["device"]: r["gateway"] for r in self.run_plan()["rows"]}
        self.assertEqual((rows["PC1"], rows["PC2"], rows["R1"]), ("10.10.0.1", "10.10.0.1", ""))

    def test_slash31(self):
        ips = self.ips(self.run_plan(p2p=31))
        self.assertEqual((ips[("R1", "GigabitEthernet0/0")], ips[("R2", "Ethernet1")]), ("10.255.0.0/31", "10.255.0.1/31"))

    def chain(self, n):
        nodes = [node(i, f"R{i}", "vios", {0: ("Gi0/0", i - 1), 1: ("Gi0/1", i)}) for i in range(1, n + 1)]
        return lab(nodes, [cable(i) for i in range(0, n + 1)])

    def test_no_overlaps(self):
        import ipaddress
        res = day0.plan(self.chain(6), addressing=True)
        nets = [ipaddress.ip_interface(r["ip"]).network for r in res["rows"] if r["ip"]]
        for i, a in enumerate(nets):
            for b in nets[i + 1:]:
                if a != b:
                    self.assertFalse(a.overlaps(b))
        self.assertEqual(len(set(nets)), 5)

    def test_pool_exhaustion(self):
        with self.assertRaises(Fail) as e:
            day0.plan(self.chain(6), addressing=True, pools={"p2p": "10.255.0.0/29"})
        self.assertIn("full", e.exception.msg)

    def test_bad_pools(self):
        for pools in ({"p2p": "nonsense"}, {"lan": "10.10.0.0/25"}, {"p2p": "10.0.0.0/16", "lan": "10.0.0.0/16"}):
            with self.assertRaises(Fail):
                self.run_plan(pools=pools)

    def test_without_addressing_no_ip(self):
        res = day0.plan(sample())
        self.assertTrue(all(r["ip"] == "" for r in res["rows"]))
        self.assertNotIn("ip address", next(d for d in res["devices"] if d["name"] == "R1")["config"])


class BuiltInSwitches(unittest.TestCase):
    """Duet D-101: nothing behind a built-in Ethernet switch or hub got an address."""

    def rows(self, typ, extra=(), nets=(1, 2, 3), **kw):
        sw = {**node(9, "SW", typ, {i: (f"e{i}", n) for i, n in enumerate(nets)}, type=typ), "ethernet": 8, **kw}
        v = lab([node(1, "R1", "vios", {0: ("Gi0/0", 1)}), node(2, "PC1", "vpcs", {0: ("eth0", 2)}, type="vpcs"),
                 node(3, "PC2", "vpcs", {0: ("eth0", 3)}, type="vpcs"), sw, *extra], [cable(n) for n in range(1, 8)])
        return {r["device"]: r["ip"] for r in day0.plan(v, addressing=True)["rows"]}

    def test_a_switch_and_a_hub_join_what_hangs_on_them(self):
        for typ in ("ethswitch", "ethhub"):
            self.assertEqual(self.rows(typ), {"R1": "10.10.0.1/24", "PC1": "10.10.0.2/24", "PC2": "10.10.0.3/24"}, typ)

    def test_vlans_are_kept_apart_and_cross_a_trunk(self):
        self.assertEqual(self.rows("ethswitch", switchports="2=access 20"), {"R1": "10.10.0.1/24", "PC1": "10.10.0.2/24", "PC2": ""})
        far = {**node(8, "SW2", "ethswitch", {0: ("e0", 4), 1: ("e1", 5), 2: ("e2", 6)}, type="ethswitch"), "ethernet": 8,
               "switchports": "0=trunk all native 1; 1=access 20"}
        pcs = [node(4, "PC3", "vpcs", {0: ("eth0", 5)}, type="vpcs"), node(5, "PC4", "vpcs", {0: ("eth0", 6)}, type="vpcs")]
        got = self.rows("ethswitch", [far, *pcs], (1, 2, 3, 4), switchports="2=access 20; 3=trunk all native 1")
        lan = lambda n: got[n].rpartition(".")[0]
        self.assertEqual((lan("R1"), lan("PC2")), (lan("PC4"), lan("PC3")))
        self.assertNotEqual(lan("R1"), lan("PC2"))
        got = self.rows("ethswitch", [far, *pcs], (1, 2, 3, 4), switchports="2=access 20; 3=trunk 1 native 1")      # 20 not let through
        self.assertEqual((got["PC2"], got["PC3"]), ("", ""))


class Render(unittest.TestCase):
    def cfg(self, name):
        res = day0.plan(sample(), addressing=True)
        return next(d for d in res["devices"] if d["name"] == name)["config"]

    def test_ios(self):
        self.assertEqual(self.cfg("R1"), (
            "hostname R1\n!\n"
            "interface GigabitEthernet0/0\n description to R2 Ethernet1\n ip address 10.255.0.1 255.255.255.252\n no shutdown\n!\n"
            "interface GigabitEthernet0/1\n description to SW GigabitEthernet0/0\n ip address 10.10.0.1 255.255.255.0\n no shutdown\n!\n"
            "end\n"))

    def test_eos(self):
        self.assertEqual(self.cfg("R2"), (
            "hostname R2\n!\ninterface Ethernet1\n   description to R1 GigabitEthernet0/0\n   no switchport\n"
            "   ip address 10.255.0.2/30\n!\nend\n"))

    def test_eos_ports_by_the_names_the_lab_gives_them(self):
        """A vEOS's card 0 is Mgmt1, card 1 Eth1: the address of card 1 went to Ethernet2 (review of ar28e, 1). A cEOS is EOS too."""
        v = lab([node(1, "A", "veos", {1: ("Eth1", 1), 0: ("Mgmt1", 2)}), node(2, "B", "ceos", {1: ("eth1", 1), 0: ("eth0", 2)}, type="docker")], [cable(1), cable(2)])
        res = {d["name"]: d["config"] for d in day0.plan(v, addressing=True, ospf=True)["devices"]}
        self.assertEqual([x for x in res["A"].splitlines() if x.startswith("interface")], ["interface Management1", "interface Ethernet1"])
        self.assertEqual([x for x in res["B"].splitlines() if x.startswith("interface")], ["interface Management0", "interface Ethernet1"])
        self.assertIn("router ospf 1", res["B"])
        self.assertIn("interface Management1\n   description to B Management0\n   ip address", res["A"])      # no switchport line: EOS refuses it there

    def test_an_frr_router_gets_its_addresses_and_ospf_in_its_own_file(self):
        v = lab([node(1, "R", "vios", {0: ("Gi0/0", 1)}), node(2, "F", "frr", {0: ("eth0", 1), 1: ("eth1", 2)}, type="docker"), node(3, "P", "vpcs", {0: ("eth0", 2)}, type="vpcs")], [cable(1), cable(2)])
        res = {d["name"]: d["config"] for d in day0.plan(v, addressing=True, ospf=True)["devices"]}
        self.assertEqual(res["F"], (
            "frr defaults traditional\nhostname F\nservice integrated-vtysh-config\nip forwarding\n!\n"
            "interface eth0\n description to R Gi0/0\n ip address 10.255.0.2/30\n no shutdown\nexit\n!\n"
            "interface eth1\n description to P eth0\n ip address 10.10.0.1/24\n no shutdown\nexit\n!\n"
            "router ospf\n ospf router-id 0.0.0.2\n passive-interface eth1\n network 10.255.0.0/30 area 0\n network 10.10.0.0/24 area 0\nexit\n!\nend\n"))
        self.assertIn("ip 10.10.0.2/24 10.10.0.1", res["P"])
        self.assertIsNone(day0.FORBIDDEN.search(res["F"]))

    def test_what_the_whole_lab_switch_does_not_route_is_said(self):
        v = lab([node(1, "FW", "fortinet", {0: ("port1", 1)}), node(2, "F", "docker", {0: ("eth0", 1)}, type="docker", image="quay.io/frrouting/frr:10")], [cable(1)])
        self.assertEqual([x.split(":")[0] for x in day0.plan(v, addressing=True, ospf=True)["notes"]], ["FW", "F"])     # its policy, the FRR
        said = day0.plan(sample(), addressing=True, ospf=True, startup={2: True, 4: True})["notes"]        # a router left as it is (review 2, 5)
        self.assertIn("R2: it keeps its own startup config: no address and no OSPF from this plan", said)
        self.assertEqual([x for x in said if x.startswith("R2")], said[-1:])                                  # and it is written none, so no word on how it gets it

    def test_a_device_its_config_does_not_reach_by_itself_is_named(self):
        """Live 12-20: a FortiGate and an ASA were written a config that never reached them, and nothing said so."""
        v = lab([node(1, "FW", "fortinet", {0: ("port1", 1)}), node(2, "ASA", "asav", {0: ("Gi0/0", 1)}), node(3, "R", "vios", {0: ("Gi0/0", 1)}),
                 node(4, "PC", "vpcs", {0: ("eth0", 1)}, type="vpcs"), node(5, "F", "frr", {0: ("eth0", 1)}, type="docker")], [cable(1)])
        import cfgrunner
        with patch.object(cfgrunner, "_own_way", lambda t: "network lines" if t == "frr" else None):
            notes = day0.plan(v, addressing=True)["notes"]
        # G step 3 (A9): both take it from a CD at their first boot now (live 12-23: A9FGT, A9ASA), so neither is named
        self.assertEqual(notes, [])
        many = {i: {"name": f"{t[0].upper()}{i}", "template": t} for i, t in enumerate(["viosl2", "viosl2", "bigip", "viosl2", "bigip", "fortinet", "asav"])}
        self.assertEqual([x.split(":")[0] for x in day0.by_hand(many, set(many))], ["B2, B4", "V0, V1, V3"])

    def test_l2_switch_has_no_address(self):
        self.assertEqual(self.cfg("SW"), (
            "hostname SW\n!\n"
            "interface GigabitEthernet0/0\n description to R1 GigabitEthernet0/1\n!\n"
            "interface GigabitEthernet0/1\n description to PC1 eth0\n!\n"
            "interface GigabitEthernet0/2\n description to PC2 eth0\n!\nend\n"))

    def test_hosts(self):
        self.assertEqual(self.cfg("PC1"), "set pcname PC1\nip 10.10.0.2/24 10.10.0.1\n")
        self.assertEqual(self.cfg("PC2"), (
            "#!/bin/sh\nhostname PC2\n# eth0: to SW GigabitEthernet0/2\nip addr add 10.10.0.3/24 dev eth0\n"
            "ip link set eth0 up\nip route add default via 10.10.0.1\n"))

    def test_fortigate_and_asa(self):
        v = lab([node(1, "FW", "fortinet", {1: ("port2", 1)}), node(2, "ASA", "asav", {1: ("Gi0/0", 1)})], [cable(1)])
        res = {d["name"]: d["config"] for d in day0.plan(v, addressing=True)["devices"]}
        self.assertEqual(res["FW"], (
            'config system global\n    set hostname FW\nend\nconfig system interface\n    edit "port2"\n'
            '        set description "to ASA GigabitEthernet0/0"\n        set mode static\n'
            '        set ip 10.255.0.1 255.255.255.252\n    next\nend\n'))
        self.assertEqual(res["ASA"], (
            "hostname ASA\n!\ninterface GigabitEthernet0/0\n description to FW port2\n nameif gigabitethernet00\n"
            " security-level 0\n ip address 10.255.0.2 255.255.255.252\n no shutdown\n!\nend\n"))

    def test_ospf_for_the_whole_lab(self):
        """A4 (owner 12-04): every router says its networks in area 0, quiet where no other router is; hosts and switches as before."""
        plain = {d["name"]: d["config"] for d in day0.plan(sample(), addressing=True)["devices"]}
        res = {d["name"]: d["config"] for d in day0.plan(sample(), addressing=True, ospf=True)["devices"]}
        self.assertEqual(res["R1"], plain["R1"][:-len("end\n")] + (
            "router ospf 1\n router-id 0.0.0.1\n passive-interface GigabitEthernet0/1\n network 10.255.0.0 0.0.0.3 area 0\n"
            " network 10.10.0.0 0.0.0.255 area 0\n!\nend\n"))
        self.assertEqual(res["R2"], plain["R2"][:-len("end\n")] + (
            "ip routing\n!\nrouter ospf 1\n   router-id 0.0.0.2\n   network 10.255.0.0/30 area 0.0.0.0\n!\nend\n"))
        for same in ("SW", "PC1", "PC2"):
            self.assertEqual(res[same], plain[same])
        self.assertNotIn("ospf", "".join(d["config"] for d in day0.plan(sample(), ospf=True)["devices"]))      # no addresses: nothing to route

    def test_ospf_on_the_firewalls(self):
        v = lab([node(1, "FW", "fortinet", {1: ("port2", 1), 2: ("port3", 2)}), node(258, "ASA", "asav", {1: ("Gi0/0", 1), 2: ("Gi0/1", 3)}),
                 node(3, "A", "vpcs", {0: ("eth0", 2)}, type="vpcs"), node(4, "B", "vpcs", {0: ("eth0", 3)}, type="vpcs")], [cable(1), cable(2), cable(3)])
        res = {d["name"]: d["config"] for d in day0.plan(v, addressing=True, ospf=True)["devices"]}
        self.assertTrue(res["FW"].endswith(
            '    next\nend\nconfig router ospf\n    set router-id 0.0.0.1\n    set passive-interface "port3"\n    config area\n        edit 0.0.0.0\n        next\n    end\n'
            '    config network\n        edit 1\n            set prefix 10.255.0.0 255.255.255.252\n            set area 0.0.0.0\n        next\n'
            '        edit 2\n            set prefix 10.10.0.0 255.255.255.0\n            set area 0.0.0.0\n        next\n    end\nend\n'), res["FW"])
        self.assertTrue(res["ASA"].endswith(
            "!\nsame-security-traffic permit inter-interface\nrouter ospf 1\n router-id 0.0.1.2\n network 10.255.0.0 255.255.255.252 area 0\n"
            " network 10.10.1.0 255.255.255.0 area 0\n!\nend\n"), res["ASA"])
        for c in res.values():
            self.assertIsNone(day0.FORBIDDEN.search(c), c)

    def test_two_routers_on_one_network_both_speak_there(self):
        v = lab([node(1, "R1", "vios", {0: ("Gi0/0", 1)}), node(2, "R2", "vios", {0: ("Gi0/0", 1)}), node(3, "P", "vpcs", {0: ("eth0", 1)}, type="vpcs")], [cable(1, hidden=False)])
        self.assertNotIn("passive", "".join(d["config"] for d in day0.plan(v, addressing=True, ospf=True)["devices"]))

    def test_names_cannot_inject_lines(self):
        v = lab([node(1, "R1\nusername x", "vios", {0: ("Gi0/0", 1)}), node(2, "R2", "vios", {0: ("Gi0/0", 1)})], [cable(1)])
        for d in day0.plan(v, addressing=True)["devices"]:
            self.assertNotRegex(d["config"], r"(?m)^username")

    def test_no_secrets_anywhere(self):
        for d in day0.plan(sample(), addressing=True)["devices"]:
            self.assertIsNone(day0.FORBIDDEN.search(d["config"]), d["config"])
            self.assertNotRegex(d["config"].lower(), r"password|secret|allowaccess|ssh|telnet|snmp")


class Selection(unittest.TestCase):
    def test_skips_existing_startup_unknown_template_and_unselected(self):
        v = lab([node(1, "R1", "vios", {0: ("Gi0/0", 1)}), node(2, "X", "mystery", {0: ("e0", 1)}),
                 node(3, "R3", "vios", {0: ("Gi0/0", 1)})], [cable(1)])
        res = day0.plan(v, startup={1: True})
        self.assertEqual([d["node"] for d in res["devices"]], [3])
        self.assertEqual([s["node"] for s in res["skipped"]], [2])
        res = day0.plan(v, selected=[1, 2], startup={1: True})
        self.assertEqual({s["node"]: s["reason"] for s in res["skipped"]}.get(1), "already has a startup config")
        self.assertEqual(res["devices"], [])

    def test_csv_neutralises_formulas(self):
        text = day0.to_csv([{"device": "=cmd", "port": "e0", "ip": "", "gateway": "", "peer": "to x"}])
        self.assertIn("'=cmd", text)


class Apply(unittest.TestCase):
    def setUp(self):
        self.calls, self.stored = [], {}
        fake_core.lab_nodes = lambda lab: {"1": {"name": "R1"}, "2": {"name": "R2", "config": "1"}, "3": {"name": "R3"}}
        fake_core.eve = self.eve
        fake_events = types.ModuleType("events")
        fake_events.record = lambda *a, **k: self.calls.append(("event", a[2]))
        fake_live = types.ModuleType("live")
        fake_live.can_edit = lambda user: None
        fake_core.LABS = "/labs"
        p = patch.dict(sys.modules, {"events": fake_events, "live": fake_live})
        p.start()
        self.addCleanup(p.stop)

    def eve(self, path, cookie, method="GET", body=None):
        self.calls.append((method, path))
        if method == "GET":
            return {"status": "success", "data": {"data": self.stored.get(path, "")}}
        return {"status": "success"}

    def ctx(self, configs):
        return types.SimpleNamespace(user={"lab": "/a.yaml", "username": "u"}, body={"configs": configs}, cookie="c")

    def test_refuses_whole_request_when_one_has_startup(self):
        with self.assertRaises(Fail) as e:
            day0.r_apply(self.ctx([{"node": 1, "data": "hostname R1\n"}, {"node": 2, "data": "hostname R2\n"}]))
        self.assertEqual(e.exception.status, 409)
        self.assertFalse([c for c in self.calls if c[0] == "PUT"])

    def test_refuses_saved_text(self):
        self.stored["/api/labs/a.yaml/configs/1"] = "hostname old\n"
        with self.assertRaises(Fail) as e:
            day0.r_apply(self.ctx([{"node": 1, "data": "hostname R1\n"}]))
        self.assertEqual(e.exception.status, 409)
        self.assertFalse([c for c in self.calls if c[0] == "PUT"])

    def test_writes_when_empty_and_logs_event(self):
        res = day0.r_apply(self.ctx([{"node": 1, "data": "hostname R1\n"}, {"node": 3, "data": "hostname R3\n"}]))
        self.assertEqual(res["written"], [1, 3])
        self.assertIn(("PUT", "/api/labs/a.yaml/configs/1"), self.calls)
        self.assertIn(("event", "experiment.day0_apply"), self.calls)

    def test_a_config_the_generator_wrote_follows_a_new_plan_one_edited_since_is_never_touched(self):
        """Step 7, proof X4: the generator's own configs follow it (the altered mark); the user's are refused as before."""
        import tempfile, day0files
        st = day0files.Store(tempfile.mkdtemp())
        LABID = "9858adcd-0000-4000-8000-000000000001"
        with patch.object(day0, "_lab_id", lambda lab: LABID), patch.object(day0files, "_store", st):
            res = day0.r_apply(self.ctx([{"node": 1, "data": "hostname R1\n"}, {"node": 3, "data": "hostname R3\n"}]))
            self.assertEqual(res["written"], [1, 3])
            self.stored["/api/labs/a.yaml/configs/1"] = "hostname R1\n"           # as EVE now keeps them
            self.stored["/api/labs/a.yaml/configs/3"] = "hostname R3\nip routing\n"   # R3 edited by hand since
            state = day0.startup_state("/a.yaml", "c", {"1": {"config": "1"}, "3": {"config": "1"}}, LABID)
            self.assertEqual(state, {1: False, 3: True})
            self.calls.clear()
            res = day0.r_apply(self.ctx([{"node": 1, "data": "hostname R1-new\n"}]))      # the re-run: R1 follows
            self.assertEqual(res["written"], [1])
            with self.assertRaises(Fail) as e:                                      # R3 is the user's: refused, nothing written
                day0.r_apply(self.ctx([{"node": 3, "data": "hostname R3-new\n"}]))
            self.assertEqual(e.exception.status, 409)

    def test_refuses_secrets_and_unknown_devices(self):
        for data in ("username admin password x\n", "enable secret 5 abc\n", "config system interface\n set allowaccess ssh\n"):
            with self.assertRaises(Fail):
                day0.r_apply(self.ctx([{"node": 1, "data": data}]))
        with self.assertRaises(Fail):
            day0.r_apply(self.ctx([{"node": 99, "data": "x"}]))
        self.assertFalse([c for c in self.calls if c[0] == "PUT"])

    def test_a_full_disk_under_an_frr_plan_says_how_far_it_got(self):
        def full(*a):
            raise OSError(28, "No space left on device")
        with patch.dict(sys.modules, {"events": types.ModuleType("events"), "day0files": types.SimpleNamespace(store=lambda: types.SimpleNamespace(plan=full))}):
            with self.assertRaises(Fail) as e:
                day0.put("/x.yaml", "c", "me", "id", {7: "x"}, {7})
        self.assertEqual(e.exception.msg, "Could not write device 7 (No space left on device); 0 device(s) already written")


class FinalAudit(unittest.TestCase):
    def test_a_mark_that_cannot_be_written_never_stops_the_configs_after_it(self):
        """D-06: the config was in the lab, the call answered 500 and the devices after it got none."""
        import day0files
        def full(*a):
            raise OSError(28, "No space left on device")
        files = types.SimpleNamespace(store=lambda: types.SimpleNamespace(generated=full), Refused=day0files.Refused)
        with patch.dict(sys.modules, {"events": types.SimpleNamespace(record=lambda *a: None), "day0files": files}), \
                patch.object(fake_core, "eve", lambda *a: {"status": "success"}, create=True):
            self.assertEqual(day0.put("/x.yaml", "c", "me", "id", {1: "hostname A\n", 2: "hostname B\n"}), [1, 2])

    def test_a_1710s_own_port_names_and_no_script_for_a_cloud_init_host(self):
        """D-01: a 1710's config named FastEthernet0/0, which it does not have. D-02: linux-host got a script nothing runs."""
        self.assertEqual([day0.port_name("ios", {"template": "c1710"}, i, n) for i, n in ((0, "fa0"), (1, "e0"), (0, "e0"))],
                         ["FastEthernet0", "Ethernet0", "FastEthernet0"])          # the last: a lab saved with the old label
        self.assertIsNone(day0.family({"template": "linux-host", "type": "qemu"}))

    def test_an_address_on_a_switch_modules_port_makes_it_a_routed_port_first(self):
        r = {**node(1, "R1", "c3725", {0: ("fa0/0", 1), 16: ("fa1/0", 2)}, type="dynamips"), "slots": {1: "NM-16ESW"}}
        text = day0.plan(lab([r, node(2, "R2", "vios", {0: ("Gi0/0", 1), 1: ("Gi0/1", 2)})], [cable(1), cable(2)]), addressing=True)["devices"][0]["config"]
        self.assertEqual(text.count(" no switchport\n ip address"), 1, text)
        self.assertLess(text.index("interface FastEthernet0/0") if "interface FastEthernet0/0" in text else text.index("interface fa0/0"), text.index("no switchport"))


if __name__ == "__main__":
    unittest.main()

"""Every module and WIC GNS3 offers for the c1710, c3725 and c7200 (EVE removal, lane L6a2), one class per family of
modules: the network modules and port adapters (Ethernet, serial, ATM, POS), the 7200's I/O cards in slot 0, and the
3725's WICs. For each: what the definitions offer, the ports and their names (eveapi/ifnames.py), Dynamips' command line
(agent/dynrun.py), the master's description of the router (clusterspec), and, where a Dynamips is on the machine, the
real one taking it. Labs made on EVE CE keep the command line and the wiring they had (EveLabsAsTheyWere)."""
import os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
from test_dynamips_wiring import LAB, ADDR, FILES, TPL, router, eth, ser       # first: it imports cluster with a fake core
from test_dynrun import entry, held_port, kill_group, own_octet, OPTS, REAL, stand_in_image
from test_iol_serial import iol
import clusterspec, devdefs, dynrun
from eveapi import ifnames

TAP = lambda i: f"nt0123abcd3i{i}"
EVE_MODULES = {"c3725": ("NM-1FE-TX", "NM-16ESW"), "c7200": ("PA-FE-TX", "PA-4E", "PA-8E")}     # EVE CE's lists, kept as they are
# What GNS3's documentation of its Dynamips templates offers (docs.gns3.com: "Dynamips template preferences" for the 7200,
# "Switching and GNS3" for the 3725's modules and WICs); the 1710 is not among its c1700 chassis and its board has no bay.
GNS3 = {"c1710": {},
        "c3725": {1: {"NM-1FE-TX", "NM-16ESW", "NM-4T"}, 2: {"NM-1FE-TX", "NM-16ESW", "NM-4T"},
                  8: {"WIC-1T", "WIC-2T"}, 9: {"WIC-1T", "WIC-2T"}, 10: {"WIC-1T", "WIC-2T"}},
        "c7200": {0: {"C7200-IO-FE", "C7200-IO-2FE", "C7200-IO-GE-E"},
                  **{s: {"PA-A1", "PA-FE-TX", "PA-2FE-TX", "PA-GE", "PA-4T+", "PA-8T", "PA-4E", "PA-8E", "PA-POS-OC3"} for s in range(1, 7)}}}


def cmd(e, **kw):
    return dynrun.command(e, "/opt/dynamips", "/img/x.image", 20001, tap=TAP, **kw)


def words(c, flag):
    return [c[i + 1] for i, w in enumerate(c) if w == flag]


def lab_node(family, slots):
    return {"type": "dynamips", "template": family, **{f"slot{s}": m for s, m in slots.items()}}


def link(iface, peer_iface=None, peer=4):
    return {"iface": iface, "local": ["127.64.1.3", 30000 + iface], "remote": [f"127.64.1.{peer}", 30000 + (peer_iface or iface)]}


class WhatIsOffered(unittest.TestCase):
    def test_the_definitions_offer_what_gns3_offers_and_dynrun_takes_exactly_that(self):
        for family, want in GNS3.items():
            with self.subTest(family=family):
                d = devdefs.get(family, "GenuineIntel")
                offered = {int(s): {m for m in ms if m} for s, ms in d["slot_modules"].items()}
                self.assertEqual(offered, want)
                self.assertEqual({s: set(ms) for s, ms in dynrun.FAMILIES[family]["bays"].items()}, want)
                self.assertEqual(set(dynrun.FAMILIES[family]["modules"]), set().union(*want.values()) if want else set())

    def test_eve_ces_own_lists_stay_as_they_were(self):
        for family, mods in EVE_MODULES.items():
            d = devdefs.get(family, "GenuineIntel")
            self.assertEqual(d["modules"], {"": "Empty", **{m: m for m in mods}})
            self.assertEqual(d["options"]["modules"]["value"], d["modules"])
        self.assertNotIn("modules", devdefs.get("c1710", "GenuineIntel"))


    def test_every_module_has_its_ports_named_and_both_sides_agree_on_them(self):
        """ifnames (the API's and the app's names) and dynrun (what is wired) give the same ports for every module in
        every bay of every family, Ethernet ones and line ones apart."""
        for family, bays in GNS3.items():
            for slot, mods in bays.items():
                for m in sorted(mods):
                    with self.subTest(family=family, slot=slot, module=m):
                        node, slots = lab_node(family, {slot: m}), {slot: m}
                        self.assertEqual(sorted(ifnames.ethernets(node)), dynrun.ifaces(family, slots))
                        self.assertEqual(sorted(ifnames.serials(node)), dynrun.ifaces(family, slots, "serial"))
                        self.assertTrue(all(n and " " not in n for n in {**ifnames.ethernets(node), **ifnames.serials(node)}.values()))
                        self.assertIn(m, ifnames.MODULES)                     # the API keeps it when a node is saved (labdoc)
        self.assertEqual(set(ifnames.MODULES), set(dynrun.MODULES))
        self.assertEqual({m: v[1:] for m, v in ifnames.MODULES.items()}, {m: v for m, v in dynrun.MODULES.items()})

    def test_a_module_in_a_bay_that_does_not_take_it_is_refused_by_the_bays_name(self):
        for family, slots, word in (("c3725", {"slot8": "NM-4T"}, "in WIC bay 0"), ("c3725", {"slot1": "WIC-1T"}, "in slot 1"),
                                    ("c3725", {"slot11": "WIC-1T"}, "no WIC bay 3"), ("c3725", {"slot0": "C7200-IO-2FE"}, "no slot 0"),
                                    ("c7200", {"slot0": "PA-8E"}, "in slot 0"), ("c7200", {"slot1": "C7200-IO-2FE"}, "in slot 1"),
                                    ("c7200", {"slot8": "WIC-1T"}, "no WIC bay 0"), ("c1710", {"slot8": "WIC-1T"}, "no WIC bay 0 to put"),
                                    ("c7200", {"slot2": "NM-4T"}, "does not take the module NM-4T")):
            with self.subTest(family=family, slots=slots), self.assertRaises(dynrun.DynError) as err:
                dynrun.slots_of(family, slots)
            self.assertIn(word, str(err.exception))


class SerialModulesAndPortAdapters(unittest.TestCase):
    def test_nm_4t_pa_4t_and_pa_8t_are_serial_ports_named_as_ios_names_them(self):
        self.assertEqual(ifnames.serials(lab_node("c3725", {2: "NM-4T"})), {32: "s2/0", 33: "s2/1", 34: "s2/2", 35: "s2/3"})
        self.assertEqual(ifnames.serials(lab_node("c7200", {1: "PA-4T+", 6: "PA-8T"})),
                         {**{16 + p: f"s1/{p}" for p in range(4)}, **{96 + p: f"s6/{p}" for p in range(8)}})
        self.assertEqual(ifnames.ethernets(lab_node("c3725", {2: "NM-4T"})), {0: "fa0/0", 1: "fa0/1"})

    def test_ethernet_adapters_gns3_adds(self):
        self.assertEqual(ifnames.ethernets(lab_node("c7200", {1: "PA-2FE-TX", 2: "PA-GE"})), {0: "fa0/0", 16: "fa1/0", 17: "fa1/1", 32: "gi2/0"})
        c = cmd(entry("c7200", slots={"1": "PA-2FE-TX", "2": "PA-GE"}, ports=(0, 16, 17, 32), idlepc="0x62f21000"))
        self.assertEqual(words(c, "-p"), ["1:PA-2FE-TX", "2:PA-GE"])
        self.assertEqual(words(c, "-s"), [f"0:0:tap:{TAP(0)}", f"1:0:tap:{TAP(16)}", f"1:1:tap:{TAP(17)}", f"2:0:tap:{TAP(32)}"])

    def test_atm_and_pos_adapters_are_point_to_point_ports_over_the_serial_scheme(self):
        self.assertEqual(ifnames.serials(lab_node("c7200", {1: "PA-A1", 2: "PA-POS-OC3"})), {16: "a1/0", 32: "po2/0"})
        self.assertEqual([dynrun.port_kind("c7200", {1: "PA-A1", 2: "PA-POS-OC3", 3: "PA-8T"}, i) for i in (0, 16, 32, 48, 17)],
                         ["eth", "atm", "pos", "serial", None])
        e = entry("c7200", slots={"1": "PA-A1", "2": "PA-POS-OC3"}, ports=(0,), links=[link(16), link(32)], idlepc="0x62f21000")
        c = cmd(e)
        self.assertEqual(words(c, "-s"), [f"0:0:tap:{TAP(0)}", "1:0:unix:serial16.dyn:serial16.run", "2:0:unix:serial32.dyn:serial32.run"])
        self.assertEqual(dynrun.serial_args(e["dyn"]["links"])[1::2], ["1/0=127.64.1.3:30016:127.64.1.4:30016", "2/0=127.64.1.3:30032:127.64.1.4:30032"])

    def test_a_tap_on_a_line_port_or_a_link_on_an_ethernet_one_is_refused(self):
        with self.assertRaises(dynrun.DynError):
            cmd(entry("c7200", slots={"1": "PA-A1"}, ports=(0, 16), idlepc="0x62f21000"))
        with self.assertRaises(dynrun.DynError) as err:
            cmd(entry("c7200", slots={"1": "PA-GE"}, ports=(0,), links=[link(16)], idlepc="0x62f21000"))
        self.assertIn("serial module", str(err.exception))


class IoCards(unittest.TestCase):
    def test_the_io_card_in_slot_0_replaces_the_boards_port(self):
        self.assertEqual(dynrun.ifaces("c7200", {0: "C7200-IO-2FE"}), [0, 1])
        self.assertEqual(dynrun.ifaces("c7200", {"0": "C7200-IO-GE-E", "1": "PA-FE-TX"}), [0, 1, 16])
        self.assertEqual(ifnames.ethernets(lab_node("c7200", {0: "C7200-IO-2FE"})), {0: "fa0/0", 1: "fa0/1"})
        self.assertEqual(ifnames.ethernets(lab_node("c7200", {0: "C7200-IO-GE-E"})), {0: "gi0/0", 1: "e0/0"})
        self.assertEqual(ifnames.ethernets(lab_node("c7200", {0: "C7200-IO-FE"})), {0: "fa0/0"})

    def test_it_goes_first_on_the_command_line_and_the_default_one_is_not_named(self):
        c = cmd(entry("c7200", slots={"0": "C7200-IO-2FE", "1": "PA-8E"}, ports=(0, 1, 16), idlepc="0x62f21000"))
        self.assertEqual(words(c, "-p"), ["0:C7200-IO-2FE", "1:PA-8E"])
        self.assertEqual(words(c, "-s"), [f"0:0:tap:{TAP(0)}", f"0:1:tap:{TAP(1)}", f"1:0:tap:{TAP(16)}"])
        same = lambda slots: cmd(entry("c7200", slots=slots, ports=(0,), idlepc="0x62f21000"))
        self.assertEqual(same({"0": "C7200-IO-FE"}), same({}))                    # what Dynamips puts there by itself

    def test_the_master_describes_its_ports_from_the_card(self):
        s = clusterspec.build(LAB, {"networks": {}, "nodes": {3: router(3, "R7", "c7200", slots={0: "C7200-IO-2FE"})}}, 3, 1, TPL["c7200"],
                              32899, {"3": "sat1"}, ADDR, FILES)
        self.assertEqual([p["iface"] for p in s["ports"]], [0, 1])
        self.assertEqual(s["dyn"]["slots"], {"0": "C7200-IO-2FE"})


class Wics(unittest.TestCase):
    def test_a_wic_bay_is_slot_8_plus_its_number_and_ios_numbers_its_ports_two_per_bay(self):
        node = lab_node("c3725", {8: "WIC-2T", 9: "WIC-1T", 10: "WIC-2T"})
        self.assertEqual(ifnames.serials(node), {128: "s0/0", 129: "s0/1", 144: "s0/2", 160: "s0/4", 161: "s0/5"})
        self.assertEqual(ifnames.ethernets(node), {0: "fa0/0", 1: "fa0/1"})
        self.assertEqual(dynrun.ifaces("c3725", {8: "WIC-2T", 9: "WIC-1T", 10: "WIC-2T"}, "serial"), [128, 129, 144, 160, 161])
        self.assertEqual(dynrun.slots_of("c3725", {"slot1": "NM-4T", "slot8": "WIC-1T", "slot10": ""}), {1: "NM-4T", 8: "WIC-1T"})

    def test_dynamips_gets_them_as_sub_slots_of_slot_0(self):
        """Dynamips' own numbering: WIC bay n is slot 0, port 16 * (n + 1); its ports follow from there."""
        self.assertEqual([dynrun.dynamips_port(i) for i in (128, 129, 144, 160, 161, 16, 0)],
                         [(0, 16), (0, 17), (0, 32), (0, 48), (0, 49), (1, 0), (0, 0)])
        e = entry(slots={"1": "NM-4T", "8": "WIC-2T", "10": "WIC-1T"}, links=[link(129), link(160), link(17)])
        c = cmd(e)
        self.assertEqual(words(c, "-p"), ["1:NM-4T", "0:16:WIC-2T", "0:48:WIC-1T"])
        self.assertEqual(words(c, "-s")[2:], ["0:17:unix:serial129.dyn:serial129.run", "0:48:unix:serial160.dyn:serial160.run",
                                              "1:1:unix:serial17.dyn:serial17.run"])

    def test_the_runner_carries_a_wics_link_and_reads_it_back(self):
        r = dynrun.runner(entry(slots={"9": "WIC-2T"}, links=[link(145)]), ["x"])
        self.assertEqual(r[3:5], ["--serial", "9/1=127.64.1.3:30145:127.64.1.4:30145"])
        self.assertEqual(dynrun.parse_serial(r[4]), (145, ("127.64.1.3", 30145), ("127.64.1.4", 30145)))

    def test_a_wic_links_to_an_iol_device_and_to_another_routers_serial_module(self):
        view = {"networks": {}, "nodes": {3: router(3, "R3", slots={8: "WIC-2T"}, ifs={129: ser(4, 1, "s0/1"), 128: ser(5, 48, "s0/0")}),
                                          4: {**iol(4, "SW4"), "interfaces": {1: ser(3, 129, "s1/0")}},
                                          5: router(5, "R5", "c7200", slots={3: "PA-4T+"}, ifs={48: ser(3, 128, "s3/0")})}}
        s = clusterspec.build(LAB, view, 3, 1, TPL["c3725"], 32899, {"3": "sat1", "4": "sat1", "5": "sat1"}, ADDR, FILES)
        self.assertEqual(s["dyn"]["links"], [{"iface": 128, "local": ["127.64.1.3", 30128], "remote": ["127.64.1.5", 30048], "peer": 5, "peer_iface": 48},
                                             {"iface": 129, "local": ["127.64.1.3", 30129], "remote": ["127.64.1.4", 30001], "peer": 4, "peer_iface": 1}])
        self.assertEqual(s["dyn"]["slots"], {"8": "WIC-2T"})
        self.assertEqual([p["iface"] for p in s["ports"]], [0, 1])                      # a WIC's ports have no tap
        self.assertEqual(clusterspec.serial_ports(view["nodes"][3]), [128, 129])

    def test_a_card_dynamips_could_not_put_in_ends_the_start(self):
        for line in (b"C3725 'R3': unable to initialize card type 'WIC-1T' (id 0)",
                     b"C1700 'R1': a card already exists in slot 0/16 (C1710-MB-1FE-1E)"):
            self.assertTrue(dynrun.BROKEN.search(line), line)

    def test_a_link_between_two_kinds_of_line_is_refused_in_a_sentence(self):
        view = {"networks": {}, "nodes": {3: router(3, "R7", "c7200", slots={1: "PA-A1"}, ifs={16: ser(4, 1, "a1/0")}),
                                          4: {**iol(4, "SW4"), "interfaces": {1: ser(3, 16, "s1/0")}},
                                          5: router(5, "R5", "c7200", slots={1: "PA-A1"}, ifs={16: ser(3, 16, "a1/0")})}}
        for nid, tpl, peer in ((3, TPL["c7200"], "SW4"), (4, {}, "R7")):
            with self.subTest(nid=nid), self.assertRaises(clusterspec.SpecError) as err:
                clusterspec.build(LAB, view, nid, 1, tpl, 32899, {"3": "sat1", "4": "sat1", "5": "sat1"}, ADDR, FILES)
            self.assertIn("a link joins two ports of one kind", str(err.exception))
            self.assertIn(peer, str(err.exception))
        both = {"networks": {}, "nodes": {3: router(3, "R7", "c7200", slots={1: "PA-A1"}, ifs={16: ser(5, 16, "a1/0")}), 5: view["nodes"][5]}}
        s = clusterspec.build(LAB, both, 3, 1, TPL["c7200"], 32899, {"3": "sat1", "5": "sat1"}, ADDR, FILES)
        self.assertEqual(s["dyn"]["links"][0]["remote"], ["127.64.1.5", 30016])         # ATM to ATM: carried


class EveLabsAsTheyWere(unittest.TestCase):
    def test_every_eve_module_in_every_slot_gives_the_command_line_and_names_it_always_had(self):
        """EVE CE's rule: slot = interface // 16, port = interface % 16, one -p per slot, one tap per port; names from
        the module's prefix. Nothing about it changed for a module EVE CE offers."""
        for family, mods in EVE_MODULES.items():
            for slot in dynrun.FAMILIES[family]["slots"]:
                if slot == 0 or slot >= dynrun.WIC_SLOT:
                    continue
                for m in mods:
                    with self.subTest(family=family, slot=slot, module=m):
                        ports = dynrun.ifaces(family, {slot: m})
                        c = cmd(entry(family, slots={str(slot): m}, ports=ports, idlepc="0x1"))
                        self.assertEqual(words(c, "-p"), [f"{slot}:{m}"])
                        self.assertEqual(words(c, "-s"), [f"{i // 16}:{i % 16}:tap:{TAP(i)}" for i in ports])
                        prefix = {"NM-1FE-TX": "fa", "NM-16ESW": "fa", "PA-FE-TX": "fa", "PA-4E": "e", "PA-8E": "e"}[m]
                        names = ifnames.ethernets(lab_node(family, {slot: m}))
                        self.assertEqual({i: n for i, n in names.items() if i >= 16}, {i: f"{prefix}{slot}/{i % 16}" for i in ports if i >= 16})
        self.assertEqual(ifnames.ethernets(lab_node("c1710", {})), {0: "fa0", 1: "e0"})      # port 0 carries FastEthernet0 (seen live, lanes/l6a.py)
        self.assertEqual(ifnames.serials(lab_node("c1710", {})), {})


@unittest.skipUnless(REAL, "no Dynamips on this machine (tools/build-dynamips.sh builds twinax lab's own)")
class RealDynamips(unittest.TestCase):
    """The real Dynamips takes every module, I/O card and WIC in every bay, with a port bound on each (taps aside: a
    serial-kind link on every line port), and runs a router with WICs until it is stopped."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dynmod-test-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.has = dynrun.probe(REAL)[1]
        self.n = own_octet(self, 67)                                                     # 127.67.<n>.0/24: this run's alone

    def free_port(self):
        return held_port(self)                                                          # the system's, held until the test ends

    def run_one(self, family, slots, image):
        d = tempfile.mkdtemp(dir=self.d)
        lines = dynrun.ifaces(family, slots, "serial")
        links = [{"iface": i, "local": [f"127.67.{self.n}.3", 30000 + i], "remote": [f"127.67.{self.n}.4", 30000 + i]} for i in lines]
        e = entry(family, slots={str(s): m for s, m in slots.items()}, ports=(), links=links, idlepc="0x0")
        argv = dynrun.runner(e, dynrun.command(e, REAL, image, self.free_port(), has=self.has))
        return subprocess.run(argv, cwd=d, capture_output=True, text=True, timeout=180)

    def test_every_bay_takes_every_module_it_offers(self):
        image = os.path.join(self.d, "bogus.image")
        with open(image, "wb") as f:
            f.write(b"not a router image\n")
        for family, bays in GNS3.items():
            for k in range(max((len(ms) for ms in bays.values()), default=1)):
                slots = {s: sorted(ms)[k % len(ms)] for s, ms in bays.items()}          # every module once, in each bay in turn
                with self.subTest(family=family, slots=slots):
                    r = self.run_one(family, slots, image)
                    # the image is not one: Dynamips ends on it, after every card was put in and every port bound
                    self.assertEqual(r.returncode, 1, r.stdout[-600:] + r.stderr[-600:])
                    self.assertIn("Dynamips ended by itself", r.stdout.strip().splitlines()[-1])
                    for bad in ("unknown card type", "unable to create NETIO", "unable to parse", "already exists", "Invalid wic",
                                "unable to initialize card", "not supported", "nvalid option"):
                        self.assertNotIn(bad, r.stdout + r.stderr)

    def test_a_card_it_refuses_is_the_reason_the_start_ends(self):
        """Not a test of the words above being absent by luck: a WIC in a bay the 3725 does not have, given to the real
        Dynamips behind the runner's back, ends the start with Dynamips' own line."""
        image = os.path.join(self.d, "bogus.image")
        with open(image, "wb") as f:
            f.write(b"not a router image\n")
        e = entry("c3725", ports=(), idlepc="0x0")
        argv = dynrun.runner(e, dynrun.command(e, REAL, image, self.free_port(), extra=["-p", "0:64:WIC-1T"], has=self.has))
        r = subprocess.run(argv, cwd=tempfile.mkdtemp(dir=self.d), capture_output=True, text=True, timeout=180)
        self.assertEqual(r.returncode, 1)
        self.assertIn("unable to initialize card type 'WIC-1T'", r.stdout.strip().splitlines()[-1])

    def test_a_router_with_wics_and_line_ports_runs_until_it_is_stopped(self):
        image = os.path.join(self.d, "loop.image")
        with open(image, "wb") as f:
            f.write(stand_in_image())
        d = tempfile.mkdtemp(dir=self.d)
        slots = {1: "NM-4T", 2: "NM-1FE-TX", 8: "WIC-2T", 9: "WIC-1T", 10: "WIC-2T"}
        links = [{"iface": i, "local": [f"127.67.{self.n}.5", 30000 + i], "remote": [f"127.67.{self.n}.6", 30000 + i]}
                 for i in dynrun.ifaces("c3725", slots, "serial")]
        e = entry("c3725", slots={str(s): m for s, m in slots.items()}, ports=(), links=links, idlepc="0x0")
        p = subprocess.Popen(dynrun.runner(e, dynrun.command(e, REAL, image, self.free_port(), has=self.has)), cwd=d,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            with self.assertRaises(subprocess.TimeoutExpired):                            # it runs: no card or port refused
                p.wait(8)
            socks = sorted(f for f in os.listdir(d) if f.startswith("serial"))
            self.assertEqual(socks, sorted(n for i in dynrun.ifaces("c3725", slots, "serial") for n in dynrun.serial_names(i)))
            p.terminate()
            self.assertEqual(p.wait(30), 0)
        finally:
            kill_group(p)                                                                  # the runner and its Dynamips
        err = p.stderr.read().decode("utf-8", "replace")
        p.stdout.close(); p.stderr.close()
        for bad in ("unknown card type", "unable to create NETIO", "Invalid wic", "already exists", "unable to initialize card"):
            self.assertNotIn(bad, err)


if __name__ == "__main__":
    unittest.main()

"""Brief DEC-C, server side (decc_routes.py): the Dynamips bays a router offers and the set_slots lab edit, the part
consoles of a device made of several VMs, and the console logins that never send a password back."""
import os, sys, threading, types, unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import unl
fake_core = types.ModuleType("core")                     # the routes' module registers into core; the real one needs /opt
fake_core.EXTRA_ROUTES = {}
with patch.dict(sys.modules, {"core": fake_core}):
    import decc_routes as dc

C7200 = {"slot_modules": {"0": {"C7200-IO-FE": "", "C7200-IO-2FE": "", "C7200-IO-GE-E": ""},
                          "1": {"": "", "PA-FE-TX": "", "PA-2FE-TX": "", "PA-4T+": ""}}}
C3725 = {"slot_modules": {"1": {"": "", "NM-1FE-TX": "", "NM-4T": ""}, "8": {"": "", "WIC-1T": "", "WIC-2T": ""}}}
DEFS = {"c7200": C7200, "c3725": C3725}
get = lambda name, vendor=None: DEFS.get(name)

LAB = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="t" id="00000000-0000-0000-0000-000000000009"><topology><nodes>
<node id="1" name="R1" type="dynamips" template="c3725" image="c3725.image" left="1" top="1">
  <slot id="1" module="NM-4T"/>
  <interface id="16" name="Se1/0" type="serial" remote_id="2" remote_if="16"/>
</node>
<node id="2" name="R2" type="dynamips" template="c7200" image="c7200.image" left="1" top="1">
  <slot id="1" module="PA-2FE-TX"/>
</node>
<node id="3" name="PC" type="vpcs" template="vpcs" image="" left="1" top="1"/>
</nodes><networks/></topology></lab>"""


def tree():
    return ET.ElementTree(ET.fromstring(LAB.split("?>", 1)[1]))


def node(t, nid):
    return t.getroot().find(f"./topology/nodes/node[@id='{nid}']")


class Bays(unittest.TestCase):
    def test_wic_bays_are_slots_from_8_and_named_as_bays(self):
        self.assertEqual([b["name"] for b in dc.bays("c3725", {}, get)], ["Slot 1", "WIC bay 0"])
        self.assertEqual(dc.bay_name(10), "WIC bay 2")

    def test_modules_dynamips_marks_not_working_are_never_offered_to_a_router_without_them(self):
        offered = {b["slot"]: [r["module"] for r in b["offered"]] for b in dc.bays("c7200", {}, get)}
        self.assertEqual(offered, {0: ["C7200-IO-FE"], 1: ["", "PA-FE-TX", "PA-4T+"]})

    def test_a_router_that_has_one_keeps_it_shown_and_marked(self):
        b = next(b for b in dc.bays("c7200", {1: "PA-2FE-TX"}, get) if b["slot"] == 1)
        self.assertEqual(b["module"], "PA-2FE-TX")
        self.assertEqual([r for r in b["offered"] if r.get("kept")], [{**dc._module_info("PA-2FE-TX"), "kept": True}])

    def test_a_bay_with_no_empty_choice_holds_its_first_module(self):
        self.assertEqual(dc.bays("c7200", {}, get)[0]["module"], "C7200-IO-FE")

    def test_an_unreadable_definition_has_no_bays_and_never_crashes(self):
        self.assertEqual(dc.bays("nope", {}, lambda *a: (_ for _ in ()).throw(ValueError("bad"))), [])


class SetSlots(unittest.TestCase):
    def apply(self, t, op, prev=None):
        return dc.apply_slots(t.getroot(), op, prev, get)

    def test_a_module_goes_in_and_the_undo_is_the_same_edit(self):
        t, prev = tree(), {}
        self.assertEqual(self.apply(t, {"op": "set_slots", "id": 1, "slots": {"8": "WIC-2T"}}, prev),
                         {"op": "set_slots", "id": 1, "slots": {"8": "WIC-2T"}})
        self.assertEqual(dc.current(node(t, 1)), {1: "NM-4T", 8: "WIC-2T"})
        self.assertEqual(prev, {"slots": {"8": ""}})
        self.apply(t, {"op": "set_slots", "id": 1, "slots": prev["slots"]})
        self.assertEqual(dc.current(node(t, 1)), {1: "NM-4T"})

    def test_refusals_change_nothing(self):
        cases = [({"id": 3, "slots": {"1": "NM-4T"}}, 400, "not a Dynamips router"),
                 ({"id": 1, "slots": {"5": "NM-4T"}}, 400, "has no slot 5"),
                 ({"id": 1, "slots": {"8": "NM-4T"}}, 400, "does not take NM-4T"),
                 ({"id": 1, "slots": {"1": ""}}, 409, "has a cable on Se1/0"),
                 ({"id": 2, "slots": {"0": "C7200-IO-2FE"}}, 409, "not offered yet"),
                 ({"id": 1, "slots": {}}, 400, "at least one bay")]
        for op, code, says in cases:
            t = tree()
            before = ET.tostring(t.getroot())
            with self.assertRaises(unl.OpError) as e:
                self.apply(t, {"op": "set_slots", **op})
            self.assertEqual(e.exception.code, code, op)
            self.assertIn(says, str(e.exception), op)
            self.assertEqual(ET.tostring(t.getroot()), before, op)

    def test_a_file_mixing_both_spellings_keeps_every_bay(self):
        """Audit 12-08, M195 (Codex part 3 A22): bays as attributes beside <slot> elements were dropped when one bay
        changed; the engine started with the elements only."""
        t = tree()
        node(t, 1).set("slot8", "WIC-1T")
        self.assertEqual(dc.current(node(t, 1)), {1: "NM-4T", 8: "WIC-1T"})
        node(t, 2).set("slot1", "PA-FE-TX")                                     # the element wins its own bay
        self.assertEqual(dc.current(node(t, 2)), {1: "PA-2FE-TX"})
        node(t, 1).find("interface").set("remote_id", "0")                     # uncabled, so slot 1 may change
        self.apply(t, {"op": "set_slots", "id": 1, "slots": {"1": "NM-1FE-TX"}})
        self.assertEqual(dc.current(node(t, 1)), {1: "NM-1FE-TX", 8: "WIC-1T"})
        self.assertNotIn("slot8", node(t, 1).attrib)

    def test_a_kept_unproven_module_may_stay_and_be_taken_out(self):
        t = tree()
        self.apply(t, {"op": "set_slots", "id": 2, "slots": {"1": "PA-2FE-TX"}})        # unchanged: allowed
        self.apply(t, {"op": "set_slots", "id": 2, "slots": {"1": "PA-FE-TX"}})
        self.assertEqual(dc.current(node(t, 2)), {1: "PA-FE-TX"})
        with self.assertRaises(unl.OpError):                                          # and never comes back as new
            self.apply(t, {"op": "set_slots", "id": 2, "slots": {"1": "PA-2FE-TX"}})


class SlotsWhileStarting(unittest.TestCase):
    def test_modules_never_change_while_a_start_of_the_router_is_pending(self):
        """Full review 12-06, C10: set_slots asked only whether the router runs; between a start's ask and its device
        running, a module change went in and the start built half the old way (pins refuse the same window)."""
        import threading
        t, applied = tree(), []
        lab = types.SimpleNamespace(tree=t, lock=threading.RLock(), apply=lambda op, who: applied.append(op) or {"ok": True})
        live = types.SimpleNamespace(remote_running=lambda lab: set(), unl=unl)
        placement = types.ModuleType("placement")
        class Fail(Exception):
            def __init__(self, code, msg):
                super().__init__(msg)
                self.code = code
        p = patch.object(dc.core, "Fail", Fail, create=True)
        p.start()
        self.addCleanup(p.stop)
        user = {"tenant": 0, "username": "u"}
        for pending, ok in ((True, False), (False, True)):
            placement.in_flight = lambda lab_id, nid, pending=pending: pending and int(nid) == 1
            with patch.dict(sys.modules, {"placement": placement}):
                if ok:
                    dc.op_set_slots(lab, {"id": 1, "slots": {"8": "WIC-2T"}}, user, None, live)
                else:
                    with self.assertRaises(Fail) as e:
                        dc.op_set_slots(lab, {"id": 1, "slots": {"8": "WIC-2T"}}, user, None, live)
                    self.assertEqual(e.exception.code, 409)
                    self.assertIn("R1 is starting", str(e.exception))
        self.assertEqual(len(applied), 1)


class Parts(unittest.TestCase):
    def test_labels(self):
        self.assertEqual([dc.part_label(n) for n in ("vfp", "vcp", "iom2", "cpm")], ["VFP", "VCP", "IOM 2", "CPM"])

    def test_a_single_vm_device_has_no_parts(self):
        self.assertEqual(dc.parts_of({"template": "vios"}, 1), [])


class Logins(unittest.TestCase):
    def test_a_password_is_never_sent_back_and_the_factory_user_prefills(self):
        nodes = {1: {"template": "vsrx"}, 2: {"template": "vios"}, 3: {"template": "csr"}}
        login = lambda t, image="": {"vsrx": (True, "root"), "csr": (True, None)}.get(t, (False, None))
        out = dc.logins(nodes, {"3": {"user": "admin", "password": "s3cret"}}, lambda n: n == 3, login, boot=lambda t: True)
        self.assertEqual(out, {"1": {"asks": True, "factory_user": "root", "user": "root", "has_password": False, "no_password": False, "has_config": False},
                               "3": {"asks": True, "factory_user": None, "user": "admin", "has_password": True, "no_password": False, "has_config": True}})
        self.assertNotIn("s3cret", repr(out))

    def test_boot_from_saved_is_said_to_need_a_secret_only_where_its_start_types_it(self):
        """A9 (G step 3): the ASAv takes its saved config from a CD at its first boot: no secret is needed for that, so the
        page's "Boot from saved needs this device's enable secret" would be wrong there; reading its config back still asks."""
        self.assertEqual([dc.boot_asks(t) for t in ("viosl2", "asav", "fortinet")], [True, False, False])
        out = dc.logins({1: {"template": "viosl2"}, 2: {"template": "asav"}}, {}, lambda n: True)
        self.assertEqual([(out[k]["has_config"], out[k].get("enable_asked")) for k in ("1", "2")], [(True, True), (False, True)])

    def test_an_enable_family_is_told_and_its_secret_and_licence_kept_never_sent_back(self):
        """Audit 12-13, D2-03: the page had no field for the enable secret or licence that every reason pointed at."""
        self.assertEqual(dc.needs_of("viosl2"), (True, False))
        self.assertEqual(dc.needs_of("asav"), (True, False))
        self.assertEqual(dc.needs_of("vmxvcp")[1], True)
        self.assertEqual(dc.needs_of("vsrx"), (False, False))
        login = lambda t, image="": (True, None)
        out = dc.logins({1: {"template": "viosl2"}}, {"1": {"enable": "En-1"}}, lambda n: True, login)
        self.assertEqual((out["1"]["enable_asked"], out["1"]["has_enable"]), (True, True))
        self.assertNotIn("En-1", repr(out))
        saved = {}
        auto = types.SimpleNamespace(lock=threading.Lock(), load=lambda p: saved.setdefault("d", {}),
                                     save=lambda p, d, c, lab: saved.update(d=d))
        c = types.SimpleNamespace(user={"role": "admin"}, body={"node": 1, "enable": "En-2"})

        class Fail(Exception):
            def __init__(self, code, msg):
                super().__init__(msg)
        with patch.object(dc, "_settings_file", lambda c: (auto, "p", "lab")), \
                patch.object(dc.core, "Fail", Fail, create=True), \
                patch.object(dc.core, "lab_nodes", lambda lab: {"1": {"template": "viosl2"}}, create=True), \
                patch.dict(sys.modules, {"live": None}):
            r = dc.r_login_post(c)                                     # the secret alone: no login asked for
            self.assertEqual((r["has_enable"], r["has_password"]), (True, False))
            self.assertEqual(saved["d"]["push"]["1"], {"enable": "En-2"})
            c.body = {"node": 1}
            with self.assertRaises(Fail):
                dc.r_login_post(c)                                     # nothing to save
            c.body = {"node": 1, "user": "admin"}
            with self.assertRaises(Fail):
                dc.r_login_post(c)                                     # a login still needs its password
            # audit 12-13, D2-04: a login whose password is really empty is saved as "" (typed as an empty answer)
            c.body = {"node": 1, "user": "admin", "no_password": True}
            r = dc.r_login_post(c)
            self.assertEqual((saved["d"]["push"]["1"]["password"], r["no_password"], r["has_password"]), ("", True, False))
            out = dc.logins({1: {"template": "viosl2"}}, saved["d"]["push"], lambda n: True, login)
            self.assertTrue(out["1"]["no_password"])
            # round 3: the enable secret can be an empty one too (ASA 8), and a saved one or a licence can go again
            c.body = {"node": 1, "enable": ""}
            r = dc.r_login_post(c)
            self.assertEqual((saved["d"]["push"]["1"].get("enable"), r.get("no_enable"), r["has_enable"]), ("", True, False))
            self.assertTrue(dc.logins({1: {"template": "viosl2"}}, saved["d"]["push"], lambda n: True, login)["1"]["no_enable"])
            for key, has in (("enable", "has_enable"), ("licence", "has_licence")):
                c.body = {"node": 1, key: "Kept-1"}
                self.assertTrue(dc.r_login_post(c)[has])
                c.body = {"node": 1, key: None}
                self.assertFalse(dc.r_login_post(c)[has])
                self.assertNotIn(key, saved["d"]["push"]["1"])
                self.assertEqual(saved["d"]["push"]["1"]["user"], "admin")       # the login itself untouched
            c.body = {"node": 1, "user": "ops"}                        # renamed with the box cleared: a password again
            with self.assertRaises(Fail):
                dc.r_login_post(c)


class DynamipsLogins(unittest.TestCase):
    def test_the_dynamips_routers_have_their_login_and_enable_fields(self):
        """Final audit D-14: a router with a console password or an enable secret could not be read, and the page had no field."""
        for t in ("c1710", "c3725", "c7200", "vios"):
            self.assertEqual((dc.login_of(t)[0], dc.needs_of(t)[0]), (True, True), t)


class Routes(unittest.TestCase):
    def test_every_route_is_registered(self):
        for k, fn in dc.ROUTES.items():
            self.assertIs(fake_core.EXTRA_ROUTES.get(k), fn, k)
        self.assertIn('"decc_routes"', open(os.path.join(HERE, "..", "..", "twinax.py")).read())


if __name__ == "__main__":
    unittest.main()

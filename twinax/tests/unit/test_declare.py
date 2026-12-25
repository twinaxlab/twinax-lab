"""F30, a lab declared in a file (release order G step 2): the plan that turns a lab into what a twinax lab file says,
read from real lab files (labstore.parse)."""
import os, sys, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import labstore  # noqa: E402

live = types.ModuleType("live")
live.LOCKED_WHILE_RUNNING = {"ram", "cpu", "image", "ethernet", "console", "serial", "nvram", "idlepc", "qemu_arch", "qemu_nic", "qemu_options"}
core = types.ModuleType("core")                       # the plan alone: no server folders
core.Fail = type("Fail", (Exception,), {"__init__": lambda self, code, msg: (setattr(self, "code", code), setattr(self, "msg", msg), Exception.__init__(self, msg), None)[3]})
core.EXTRA_ROUTES = {}
with patch.dict(sys.modules, {"live": live, "core": core}):
    import declare  # noqa: E402

BASE = """version: 1
id: "8389f4fd-5044-466e-bccc-9cb9c2bfee39"
name: wan
meta:
  author: Ana
topology:
  nodes:
    - id: 1
      name: R1
      type: iol
      template: iol
      image: L3.bin
      ethernet: 1
      ram: 1024
      left: 100
      top: 100
      config: 1
      interfaces:
        - {id: 0, name: e0/0, type: ethernet}
        - {id: 16, name: e0/1, type: ethernet, network_id: 1}
    - id: 2
      name: R2
      type: iol
      template: iol
      image: L3.bin
      ethernet: 1
      ram: 1024
      left: 300
      top: 100
      interfaces:
        - {id: 0, name: e0/0, type: ethernet}
    - id: 3
      name: PC1
      type: vpcs
      template: vpcs
      left: 100
      top: 300
      interfaces:
        - {id: 0, name: eth0, type: ethernet, network_id: 1}
  networks:
    - {id: 1, type: bridge, name: LAN, left: 100, top: 200, visibility: 1, icon: lan.png}
  links:
    - endpoints: ["R1:e0/0", "R2:e0/0"]
      id: 2
      type: bridge
      name: Net-R1iface_0
      left: 200
      top: 100
      visibility: 0
      icon: lan.png
objects:
  configs:
    - id: 1
      text: |
        hostname R1
"""


def tree(text):
    return labstore.parse(text).tree


def said(cur, want, running=()):
    with patch.dict(sys.modules, {"live": live}):
        return [s for s, _ in declare.plan(tree(cur), tree(want), set(running))]


class Plan(unittest.TestCase):
    def test_the_same_file_changes_nothing(self):
        self.assertEqual(said(BASE, BASE, running={1, 2, 3}), [])

    def test_a_running_devices_uuid_is_its_own_and_the_files_changes_nothing(self):
        """Review of G5 parts 3 and 4, item 1: uuid is a setting now (a Nokia licence names it); a file applied again,
        whose uuids a lab made from it never keeps, must not stop and restart every running device to copy them in."""
        have = BASE.replace("      name: R2\n", "      name: R2\n      uuid: 11111111-1111-4111-8111-111111111111\n")
        want = BASE.replace("      name: R2\n", "      name: R2\n      uuid: 22222222-2222-4222-8222-222222222222\n")
        self.assertEqual(said(have, want, running={2}), [])

    def test_a_setting_a_place_and_a_running_device(self):
        want = BASE.replace("      ram: 1024\n      left: 300", "      ram: 2048\n      left: 320")
        self.assertEqual(said(BASE, want), ["change R2: left, ram"])
        self.assertEqual(said(BASE, want, running={2}), ["stop R2 to change its ram", "change R2: left, ram", "start R2 again"])
        moved = BASE.replace("      left: 300", "      left: 320")
        self.assertEqual(said(BASE, moved, running={2}), ["change R2: left"])           # moved while it runs: it keeps running

    def test_a_device_added_and_one_removed_with_its_cables(self):
        want = BASE.replace("""    - id: 3
      name: PC1""", """    - id: 3
      name: PC2""")
        self.assertEqual(said(BASE, want, running={3}), ["stop PC1", "remove PC1", "add PC2", "plug PC2 eth0 into LAN"])

    def test_cables_rewired_by_name(self):
        want = BASE.replace('endpoints: ["R1:e0/0", "R2:e0/0"]', 'endpoints: ["R1:e0/0", "PC1:eth0"]') \
                   .replace("        - {id: 0, name: eth0, type: ethernet, network_id: 1}", "        - {id: 0, name: eth0, type: ethernet}")
        self.assertEqual(said(BASE, want), ["unplug PC1 eth0 from LAN", "take away the cable R1 e0/0 to R2 e0/0", "cable PC1 eth0 to R1 e0/0"])

    def test_a_network_removed_and_a_type_changed(self):
        want = BASE.replace("type: bridge, name: LAN", "type: nat, name: LAN")
        self.assertEqual(said(BASE, want), ["remove the network LAN", "add the network LAN", "plug PC1 eth0 into LAN", "plug R1 e0/1 into LAN"])
        gone = BASE.replace("    - {id: 1, type: bridge, name: LAN, left: 100, top: 200, visibility: 1, icon: lan.png}\n", "") \
                   .replace(", network_id: 1}", "}")
        self.assertEqual(said(BASE, gone), ["remove the network LAN"])                  # its plugs go with it

    def test_a_device_that_changes_type_is_made_again_and_started_again(self):
        want = BASE.replace("      type: iol\n      template: iol\n      image: L3.bin\n      ethernet: 1\n      ram: 1024\n      left: 300",
                            "      type: qemu\n      template: vios\n      image: vios-15\n      ethernet: 1\n      ram: 1024\n      left: 300")
        self.assertEqual(said(BASE, want, running={2}), ["stop R2", "remove R2: it is now a vios", "add R2", "cable R1 e0/0 to R2 e0/0", "start R2 again"])

    def test_startup_configs_and_details(self):
        want = BASE.replace("hostname R1", "hostname R1-new").replace("author: Ana", "author: Bo")
        self.assertEqual(said(BASE, want), ["set the startup config of R1", "change the lab's details: author"])
        none = BASE[:BASE.index("objects:")]
        self.assertEqual(said(BASE, none), [])                                           # no configs part: left as they are

    def test_a_part_the_file_leaves_out_is_left_as_it_is(self):
        only_meta = 'version: 1\nid: "8389f4fd-5044-466e-bccc-9cb9c2bfee39"\nname: wan\nmeta:\n  author: Bo\n'
        self.assertEqual(said(BASE, only_meta), ["change the lab's details: author"])

    def test_a_cable_on_a_port_that_goes_is_taken_away_before_the_port_count_changes(self):
        """Review of step 2, item 2: the port count refuses while a cable sits on a port it removes."""
        cur = BASE.replace("      ethernet: 1\n      ram: 1024\n      left: 100", "      ethernet: 2\n      ram: 1024\n      left: 100") \
                  .replace("        - {id: 16, name: e0/1, type: ethernet, network_id: 1}",
                           "        - {id: 16, name: e0/1, type: ethernet, network_id: 1}\n        - {id: 1, name: e1/0, type: ethernet, network_id: 1}")
        self.assertEqual(said(cur, BASE), ["unplug R1 e1/0 from LAN", "change R1: ethernet"])

    def test_an_iols_serial_cables_are_taken_away_and_made_again_around_a_group_change(self):
        """Review of step 2, item 2: an IOL's serial ports are numbered after its Ethernet groups, so its group change is
        refused while it has a serial cable: the cable goes first and comes back on the renumbered port."""
        ser = lambda s, me: s.replace(f"      name: {me}\n", f"      name: {me}\n      serial: 1\n", 1)
        cur = BASE.replace("        - {id: 16, name: e0/1, type: ethernet, network_id: 1}",
                           "        - {id: 16, name: e0/1, type: ethernet, network_id: 1}\n        - {id: 1, name: s1/0, type: serial, remote_id: 2, remote_if: 1}") \
                  .replace("        - {id: 0, name: e0/0, type: ethernet}\n    - id: 3",
                           "        - {id: 0, name: e0/0, type: ethernet}\n        - {id: 1, name: s1/0, type: serial, remote_id: 1, remote_if: 1}\n    - id: 3")
        cur = ser(ser(cur, "R1"), "R2")
        want = cur.replace("      ethernet: 1\n      ram: 1024\n      left: 100", "      ethernet: 2\n      ram: 1024\n      left: 100") \
                  .replace("{id: 1, name: s1/0, type: serial, remote_id: 2, remote_if: 1}", "{id: 2, name: s2/0, type: serial, remote_id: 2, remote_if: 1}") \
                  .replace("{id: 1, name: s1/0, type: serial, remote_id: 1, remote_if: 1}", "{id: 1, name: s1/0, type: serial, remote_id: 1, remote_if: 2}")
        self.assertEqual(said(cur, want), ["take away the cable R1 s1/0 to R2 s1/0", "change R1: ethernet", "cable R1 s2/0 to R2 s1/0"])
        left_out = cur.replace("      name: R1\n      serial: 1\n", "      name: R1\n", 1)              # a key the file leaves out: as it is
        self.assertEqual(said(cur, left_out), [])
        ram = cur.replace("      ram: 1024\n      left: 300", "      ram: 2048\n      left: 300")
        self.assertEqual(said(cur, ram), ["change R2: ram"])                            # no group change: the serial cable stays

    def test_two_devices_with_one_name_are_refused(self):
        twice = BASE[:BASE.index("  links:")].replace("      name: PC1", "      name: R2")      # no cable names it: the reader takes it
        with self.assertRaisesRegex(Exception, "the file has two devices called R2"):
            said(BASE, twice)


class Run(unittest.TestCase):
    """declare.run with live's verbs stood in: what reaches them, in which order (review of step 2, items 1 and 4)."""

    def setUp(self):
        import threading
        self.calls, self.running = [], {2}
        L = types.ModuleType("live")
        L.LOCKED_WHILE_RUNNING = live.LOCKED_WHILE_RUNNING

        def verb_and_wait(lab, verb, ids, user, cookie=None):
            self.calls.append(("wait", verb, list(ids)))
            self.polls = 0
            return {int(i): (True, "stopped") for i in ids}

        def remote_running(lab):                          # the machine's report clears a moment after the stop's answer
            self.polls += 1
            return set(self.running) if self.polls < 3 else set()

        def do_op(path, op, user, cookie):
            self.calls.append(("op", op["op"], op.get("nodes") or op.get("id")))
            if op["op"] == self.refuse:
                raise core.Fail(409, "refused here")
        L.verb_and_wait, L.remote_running, L.do_op = verb_and_wait, remote_running, do_op
        L.node_name = lambda lab, i: {1: "R1", 2: "R2", 3: "PC1"}[int(i)]
        L.add_built = lambda lab, nodes, user: (self.calls.append(("add", nodes[0])), (None, "/wan.yaml"))[1]
        self.refuse = None
        eng = types.ModuleType("engine")
        eng._observe = lambda *a: None
        labdoc = types.ModuleType("eveapi.labdoc")
        labdoc.MAX_NODE = 1024
        self.lab = types.SimpleNamespace(tree=tree(BASE), path="/x/wan.yaml", lock=threading.RLock(), reload_if_changed=lambda: None)
        p = patch.dict(sys.modules, {"live": L, "engine": eng, "eveapi.labdoc": labdoc})
        p.start()
        self.addCleanup(p.stop)

    def steps(self, want, running=(2,)):
        return declare.plan(self.lab.tree, tree(want), set(running))

    def test_a_stop_is_waited_for_before_the_change_that_needs_it(self):
        want = BASE.replace("      ram: 1024\n      left: 300", "      ram: 2048\n      left: 300")
        declare.run(self.lab, self.steps(want), {"username": "a"}, None)
        self.assertEqual(self.calls, [("wait", "stop", [2]), ("op", "set_node", 2), ("op", "start", [2])])
        self.assertGreaterEqual(self.polls, 3)                 # waited until R2 was no longer reported running

    def test_a_run_stopped_half_way_starts_again_what_it_stopped(self):
        want = BASE.replace("      ram: 1024\n      left: 300", "      ram: 2048\n      left: 300")
        self.refuse = "set_node"
        with self.assertRaises(core.Fail) as e:
            declare.run(self.lab, self.steps(want), {"username": "a"}, None)
        self.assertIn('Stopped at "change R2: ram"', e.exception.msg)
        self.assertIn("Started again: R2.", e.exception.msg)
        self.assertEqual(self.calls[-1], ("op", "start", [2]))

    def test_a_lab_that_cannot_be_saved_still_starts_again_what_it_stopped(self):
        """Review of step 2, round 2, item 1: a full disk at a save (lab.flush raises OSError) is said like a refusal."""
        want = BASE.replace("      ram: 1024\n      left: 300", "      ram: 2048\n      left: 300") \
                   .replace("      name: PC1", "      name: PC9").replace("type: ethernet, network_id: 1}\n  networks", "type: ethernet}\n  networks")
        def full(*a):
            raise OSError("the lab could not be saved")
        sys.modules["live"].add_built = full
        with self.assertRaises(core.Fail) as e:
            declare.run(self.lab, self.steps(want), {"username": "a"}, None)
        self.assertIn('Stopped at "add PC9": the lab could not be saved', e.exception.msg)
        self.assertIn("Started again: R2.", e.exception.msg)
        self.assertEqual(self.calls[-1], ("op", "start", [2]))

    def test_a_device_added_from_the_file_gets_a_uuid_of_its_own(self):
        want = BASE.replace("    - id: 3\n      name: PC1", "    - id: 3\n      name: PC1\n      uuid: 22222222-2222-4222-8222-222222222222") \
                   .replace("      name: PC1", "      name: PC9").replace("type: ethernet, network_id: 1}\n  networks", "type: ethernet}\n  networks")
        declare.run(self.lab, self.steps(want, running=()), {"username": "a"}, None)
        added = [c[1] for c in self.calls if c[0] == "add"]
        self.assertEqual([a["name"] for a in added], ["PC9"])
        self.assertTrue(added[0]["uuid"] and added[0]["uuid"] != "22222222-2222-4222-8222-222222222222")


if __name__ == "__main__":
    unittest.main()

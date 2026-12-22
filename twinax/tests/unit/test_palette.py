"""The palette (engine step 7, Task 3; proof X5): grouped by kind, measured types fastest first, unmeasured ones keep their
place, the order changes only when the palette is opened again, nothing is preselected, a type with no readiness line
shows no time; and the read the app makes (enginev1.palette_entries) from EVE's templates and twinax's shipped types."""
import os, shutil, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import devtypes, palette

LINE = {"readiness": {"pattern": "Press RETURN"}}


def tile(tid, kind="router", ready=None, ram=None, line=True, installed=True, **t):
    return palette.entry(tid, {"kind": kind, **(LINE if line else {}), **t}, installed, measured={"ready_s": ready, "ram_mb": ram} if ready or ram else None)


class Order(unittest.TestCase):
    def test_grouped_by_kind_in_the_spec_order(self):
        out, _ = palette.build([tile("a", "service"), tile("b", "switch"), tile("c", "router"), tile("d", "host"), tile("e", "firewall")], {})
        self.assertEqual([g["kind"] for g in out["groups"]], ["router", "switch", "host", "firewall", "service"])

    def test_measured_fastest_first_ties_by_name_then_unmeasured_in_their_old_place(self):
        entries = [tile("iol", ready=7.1, ram=180), tile("vios", ready=36.6, ram=512), tile("csr"), tile("frr", ready=7.1, ram=40,
                   label="FRR"), tile("arista")]
        out, order = palette.build(entries, {"router": ["vios", "csr", "frr", "iol", "arista"]})
        self.assertEqual([t["id"] for t in out["groups"][0]["types"]], ["frr", "iol", "vios", "csr", "arista"])
        frr = out["groups"][0]["types"][0]
        self.assertEqual((frr["ready_s"], frr["ram_mb"], frr["measured"]), (7.1, 40, True))
        self.assertNotIn("ready_s", out["groups"][0]["types"][3])                 # csr: "not measured yet", in its place
        self.assertEqual(order["router"], ["frr", "iol", "vios", "csr", "arista"])

    def test_a_new_measurement_moves_a_tile_only_at_the_next_opening(self):
        first, order = palette.build([tile("a", ready=20), tile("b"), tile("c", ready=10)], {})
        again, order2 = palette.build([tile("a", ready=20), tile("b"), tile("c", ready=10)], order)
        self.assertEqual(first, again)                                           # nothing new: the same palette
        self.assertEqual(order, order2)
        later, _ = palette.build([tile("a", ready=20), tile("b", ready=5), tile("c", ready=10)], order2)
        self.assertEqual([t["id"] for t in later["groups"][0]["types"]], ["b", "c", "a"])

    def test_no_readiness_line_no_time_but_ram_shows(self):
        t = tile("vpcs", "host", ready=0.4, ram=3, line=False)
        self.assertFalse(t["measured"])
        self.assertNotIn("ready_s", t)
        self.assertEqual(t["ram_mb"], 3)

    def test_nothing_is_preselected_and_a_missing_image_says_how_to_get_it(self):
        t = tile("frr", installed=False, get={"how": "pull", "image": "quay.io/frrouting/frr:10.2.1"})
        self.assertEqual(t["get"], "pull")
        self.assertFalse(t["installed"])
        self.assertFalse(any(k in t for k in ("selected", "default", "preselected")))
        self.assertNotIn("get", tile("frr", installed=True, get={"how": "pull"}))

    def test_173_types_12_measured_open_fast_and_none_out_of_sight(self):
        entries = [tile(f"t{i:03d}", palette.KINDS[i % 5], ready=float(i) if i % 14 == 0 else None) for i in range(173)]
        t0 = time.perf_counter()
        out, order = palette.build(entries, {})
        palette.build(entries, order)
        ms = (time.perf_counter() - t0) * 1000
        self.assertLess(ms, 50)
        self.assertEqual(sum(len(g["types"]) for g in out["groups"]), 173)
        self.assertEqual(sum(t["measured"] for g in out["groups"] for t in g["types"]), 12)

    def test_the_order_file_is_written_only_when_it_changed(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "engine", "palette-order.json")
            self.assertTrue(palette.save_order(p, {"router": ["a"]}, {}))
            self.assertEqual(palette.load_order(p), {"router": ["a"]})
            self.assertFalse(palette.save_order(p, {"router": ["a"]}, {"router": ["a"]}))
        finally:
            shutil.rmtree(d)


class Note(unittest.TestCase):
    def test_a_parked_device_keeps_its_note_in_the_palette(self):
        """vQFX parked 12-09: the note reaches the palette tile the pickers show after it loads (Codex review 12-09:
        it was dropped there); from the definition, or from the multi-VM bundle; none on other devices."""
        info = {"vqfxre": {"note": "Not yet supported: x"}, "vios": {"note": ""}}
        self.assertEqual(palette.note_of("vqfxre", info), "Not yet supported: x")
        self.assertTrue(palette.note_of("vqfxpair", info).startswith("Not yet supported"))
        self.assertEqual(palette.note_of("vios", info), "")
        t = palette.entry("vqfxpair", {"kind": "switch"}, True, note=palette.note_of("vqfxpair", info))
        self.assertTrue(t["note"].startswith("Not yet supported"))
        self.assertNotIn("note", tile("vios"))


if __name__ == "__main__":
    unittest.main()

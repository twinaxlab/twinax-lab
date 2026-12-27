"""Brief L6f: Frame Relay and ATM switching (agent/l6f_fratm.py): Q.922 addresses, the three LMIs answered from the
network side, PVC status, DLCI relabelling; ATM VC and VP switching with the HEC worked out again."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import l6f_fratm as fr


def enquiry(kind, report=fr.FULL, send=5, recv=4):
    """A DTE's STATUS ENQUIRY as a router sends it."""
    if kind == fr.LMI_CISCO:
        return bytes([0xFC, 0xF1, 0x03, 0x09, 0x00, 0x75, 0x01, 0x01, report, 0x03, 0x02, send, recv])
    if kind == fr.LMI_ANSI:
        return bytes([0x00, 0x01, 0x03, 0x08, 0x00, 0x75, 0x95, 0x01, 0x01, report, 0x03, 0x02, send, recv])
    return bytes([0x00, 0x01, 0x03, 0x08, 0x00, 0x75, 0x51, 0x01, report, 0x53, 0x02, send, recv])


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Addresses(unittest.TestCase):
    def test_dlci_round_trip_keeps_the_other_bits(self):
        for d in (0, 16, 100, 102, 511, 1007, 1023):
            a = fr.address(d)
            self.assertEqual(fr.dlci_of(a + b"\x03\xcc"), d)
        f = bytes([(102 >> 4) << 2 | 0x02, ((102 & 0xF) << 4) | 0x0F]) + b"payload"     # C/R, FECN, BECN, DE all set
        g = fr.with_dlci(f, 201)
        self.assertEqual(fr.dlci_of(g), 201)
        self.assertEqual(g[0] & 0x03, 0x02)
        self.assertEqual(g[1] & 0x0F, 0x0F)
        self.assertEqual(g[2:], b"payload")

    def test_not_an_address(self):
        self.assertIsNone(fr.dlci_of(b"\x01"))
        self.assertIsNone(fr.dlci_of(b"\x01\x01xx"))          # EA set in the first octet: a one-octet address
        self.assertIsNone(fr.dlci_of(b"\x00\x00xx"))          # no EA in the second


class Lmi(unittest.TestCase):
    def test_each_lmi_is_recognised_and_parsed(self):
        for kind in (fr.LMI_ANSI, fr.LMI_Q933, fr.LMI_CISCO):
            e = fr.parse_enquiry(enquiry(kind, fr.LINK_ONLY, 9, 8))
            self.assertEqual(e, {"kind": kind, "report": fr.LINK_ONLY, "send": 9, "recv": 8}, kind)

    def test_answered_in_the_form_asked_with_sequence_numbers(self):
        clock = Clock()
        sw = fr.FrSwitch([(0, 102, 1, 201)], clock=clock)
        for kind, ie_link in ((fr.LMI_ANSI, 0x03), (fr.LMI_Q933, 0x53), (fr.LMI_CISCO, 0x03)):
            out = sw.frame_in(0, enquiry(kind, fr.LINK_ONLY, 7, 6))
            self.assertEqual(len(out), 1)
            port, ans = out[0]
            self.assertEqual(port, 0)
            self.assertEqual(fr.lmi_kind(ans), kind)
            self.assertEqual(ans[5], fr.STATUS)
            i = ans.index(bytes([ie_link, 2]))
            self.assertEqual(ans[i + 3], 7)                       # their send sequence comes back as our receive sequence
        self.assertEqual(sw.seq[0], 3)                            # ours went 1, 2, 3

    def test_full_status_lists_the_port_pvcs_new_once_active_when_far_end_heard(self):
        clock = Clock()
        sw = fr.FrSwitch([(0, 102, 1, 201), (0, 103, 2, 301)], clock=clock)
        sw.frame_in(1, enquiry(fr.LMI_ANSI, fr.LINK_ONLY))     # port 1's router is up
        _, ans = sw.frame_in(0, enquiry(fr.LMI_ANSI, fr.FULL))[0]
        pvcs = [ans[i + 2:i + 5] for i in range(len(ans) - 4) if ans[i] == 0x07 and ans[i + 1] == 3]
        self.assertEqual(len(pvcs), 2)
        dl = lambda b: ((b[0] & 0x3F) << 4) | ((b[1] >> 3) & 0x0F)
        st = {dl(b): b[2] for b in pvcs}
        self.assertEqual(set(st), {102, 103})
        self.assertTrue(st[102] & 0x02 and st[102] & 0x08)        # active (port 1 heard), new
        self.assertFalse(st[103] & 0x02)                          # port 2 never heard: inactive
        _, again = sw.frame_in(0, enquiry(fr.LMI_ANSI, fr.FULL))[0]
        pv = [again[i + 2:i + 5] for i in range(len(again) - 4) if again[i] == 0x07 and again[i + 1] == 3]
        self.assertFalse(any(b[2] & 0x08 for b in pv))             # "new" said once
        clock.t += fr.ACTIVE_FOR_S + 1                           # port 1 silent since: inactive
        self.assertFalse(sw.active(0, 102))

    def test_a_pvc_over_a_cable_to_another_switch_is_active(self):
        """Final audit A-03: both switches waited for the other to speak first, so neither router ever saw its PVC up."""
        self.assertTrue(fr.FrSwitch([(0, 102, 1, 201)], clock=Clock(), trunks=[1]).active(0, 102))
        import l6f_swrun
        conf = {"kind": "frswitch", "map": [[0, 102, 1, 201]], "links": [{"iface": 0}, {"iface": 1, "switch": True}]}
        self.assertEqual([l6f_swrun.Switch(conf).engine.active(*x) for x in ((0, 102), (1, 201))], [True, False])

    def test_cisco_pvc_ie_has_its_bandwidth_octets(self):
        ie = fr.pvc_ie(fr.LMI_CISCO, 102, True)
        self.assertEqual(ie[:2], bytes([0x07, 6]))
        self.assertEqual(len(ie), 8)
        # second pass P-16: the Cisco LMI's DLCI is a plain 16-bit number (Linux hdlc_fr.c, LMI_CISCO); read the ANSI way
        # a router took 1712 for 102. Known bytes for DLCI 102, active
        self.assertEqual(ie, bytes.fromhex("0706006602000000"))
        self.assertEqual(fr.pvc_ie(fr.LMI_CISCO, 201, False, new=True), bytes.fromhex("070600c908000000"))
        self.assertEqual(fr.pvc_ie(fr.LMI_ANSI, 102, True), bytes([0x07, 3, 0x06, 0xB0, 0x82]))      # ANSI unchanged


class Switching(unittest.TestCase):
    def test_data_frame_relabelled_both_ways_and_unknown_dropped(self):
        sw = fr.FrSwitch([(0, 102, 1, 201)])
        f = fr.address(102) + b"\x03\xcc\x45IP"
        (port, g), = sw.frame_in(0, f)
        self.assertEqual((port, fr.dlci_of(g), g[2:]), (1, 201, f[2:]))
        (port, h), = sw.frame_in(1, g)
        self.assertEqual((port, fr.dlci_of(h)), (0, 102))
        self.assertEqual(sw.frame_in(0, fr.address(999) + b"x"), [])
        self.assertEqual(sw.frame_in(2, fr.address(102) + b"x"), [])     # the right DLCI on another port
        self.assertEqual(sw.counts["dropped"], 2)
        self.assertEqual(sw.per_pvc[(0, 102)], 1)


class Atm(unittest.TestCase):
    def cell(self, vpi, vci, pt=0, payload=b"\xaa" * 48):
        h = bytes([(vpi >> 4) & 0x0F, ((vpi & 0x0F) << 4) | (vci >> 12), (vci >> 4) & 0xFF, ((vci & 0x0F) << 4) | pt])
        return h + bytes([fr.hec(h)]) + payload

    def test_hec_known_answer(self):
        # an idle cell (I.432): header 00 00 00 01 has HEC 0x52
        self.assertEqual(fr.hec(b"\x00\x00\x00\x01"), 0x52)

    def test_vc_switching_relabels_and_rewrites_hec(self):
        sw = fr.AtmSwitch([((0, 1, 100), (1, 2, 200))])
        (port, c), = sw.cell_in(0, self.cell(1, 100, pt=2))
        self.assertEqual(port, 1)
        self.assertEqual(fr.cell_ids(c), (2, 200))
        self.assertEqual(c[4], fr.hec(c[:4]))
        self.assertEqual(c[3] & 0x0F, 2)                           # PT and CLP kept
        (port, d), = sw.cell_in(1, c)
        self.assertEqual((port, fr.cell_ids(d)), (0, (1, 100)))

    def test_vp_switching_keeps_vci_and_vc_wins(self):
        with self.assertRaises(ValueError):                                # audit 12-08, M9: a VCI on one end only
            fr.AtmSwitch([((0, 1, None), (1, 2, 100))])
        sw = fr.AtmSwitch([((0, 5, None), (2, 6, None)), ((0, 5, 300), (1, 9, 900))])
        (port, c), = sw.cell_in(0, self.cell(5, 4))               # an OAM F4 cell rides the VP
        self.assertEqual((port, fr.cell_ids(c)), (2, (6, 4)))
        (port, c), = sw.cell_in(0, self.cell(5, 300))
        self.assertEqual((port, fr.cell_ids(c)), (1, (9, 900)))

    def test_bad_hec_short_and_unknown_dropped(self):
        sw = fr.AtmSwitch([((0, 1, 100), (1, 2, 200))])
        bad = bytearray(self.cell(1, 100)); bad[4] ^= 0xFF
        self.assertEqual(sw.cell_in(0, bytes(bad)), [])
        self.assertEqual(sw.cell_in(0, b"\x00\x01"), [])
        self.assertEqual(sw.cell_in(0, self.cell(7, 77)), [])
        self.assertEqual((sw.counts["bad_hec"], sw.counts["dropped"]), (1, 2))
        (port, c), = sw.cell_in(0, self.cell(1, 100)[:4] + b"\xaa" * 48)   # a 52-octet cell (no HEC) is switched as it is
        self.assertEqual((port, len(c), fr.cell_ids(c)), (1, 52, (2, 200)))


if __name__ == "__main__":
    unittest.main()

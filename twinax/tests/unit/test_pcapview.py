import os
import shutil
import struct
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg); self.code = code; self.msg = msg


core = types.ModuleType("core")
core.TICKS = []
core.Fail, core.EXTRA_ROUTES, core.captures, core.CAPDIR = Fail, {}, {}, "/unused"
with patch.dict(sys.modules, {"core": core}):
    import pcapview

HAVE_TSHARK = os.path.exists(pcapview.TSHARK)
need_tshark = unittest.skipUnless(HAVE_TSHARK, "tshark not installed here: decoding tests skipped")

MAC_A, MAC_B = bytes.fromhex("020000000001"), bytes.fromhex("020000000002")


def csum(b):
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
    s = (s & 0xFFFF) + (s >> 16)
    return ~((s & 0xFFFF) + (s >> 16)) & 0xFFFF


def arp_frame():
    arp = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + MAC_A + bytes([10, 0, 0, 1]) + bytes(6) + bytes([10, 0, 0, 2])
    return b"\xff" * 6 + MAC_A + b"\x08\x06" + arp


def icmp_frame():
    icmp = struct.pack("!BBHHH", 8, 0, 0, 1, 1) + b"abcdefgh"
    icmp = icmp[:2] + struct.pack("!H", csum(icmp)) + icmp[4:]
    ip = struct.pack("!BBHHHBBH", 0x45, 0, 20 + len(icmp), 1, 0, 64, 1, 0) + bytes([10, 0, 0, 1]) + bytes([10, 0, 0, 2])
    ip = ip[:10] + struct.pack("!H", csum(ip)) + ip[12:]
    return MAC_B + MAC_A + b"\x08\x00" + ip + icmp


def write_pcap(path, frames):
    with open(path, "wb") as f:
        f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        for i, fr in enumerate(frames):
            f.write(struct.pack("<IIII", 1700000000 + i, 0, len(fr), len(fr)) + fr)


class PcapView(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.addCleanup(patch.stopall)
        patch.object(core, "CAPDIR", self.dir).start()
        self.pcap = os.path.join(self.dir, "1-5-0.pcap")
        write_pcap(self.pcap, [arp_frame(), icmp_frame(), icmp_frame(), arp_frame(), icmp_frame()])
        patch.dict(core.captures, {"1-5-0": {"file": self.pcap}}).start()
        pcapview._rows.clear()
        pcapview._valid.clear()

    def test_unknown_and_unsafe_ids(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside)
        evil = os.path.join(outside, "x.pcap")
        write_pcap(evil, [arp_frame()])
        core.captures["../x"] = {"file": evil}
        core.captures["2-1-0"] = {"file": evil}
        link = os.path.join(self.dir, "link.pcap")
        os.symlink(evil, link)
        core.captures["3-1-0"] = {"file": link}
        for cid in ("nope", "../x", "2-1-0", "3-1-0", "", None):
            with self.assertRaises(core.Fail) as e:
                pcapview.packets(cid)
            self.assertEqual(e.exception.code, 404, cid)

    def test_filter_limits(self):
        with self.assertRaises(core.Fail) as e:
            pcapview.packets("1-5-0", flt="a" * 201)
        self.assertEqual(e.exception.code, 400)
        with self.assertRaises(core.Fail) as e:
            pcapview.packets("1-5-0", flt="arp\nicmp")
        self.assertEqual(e.exception.code, 400)
        with self.assertRaises(core.Fail) as e:
            pcapview.packets("1-5-0", offset="x")
        self.assertEqual(e.exception.code, 400)

    @need_tshark
    def test_bad_filter_is_rejected_with_message(self):
        with self.assertRaises(core.Fail) as e:
            pcapview.packets("1-5-0", flt="icmp &&& (")
        self.assertEqual(e.exception.code, 400)
        self.assertTrue(e.exception.msg)

    @need_tshark
    def test_rows_are_parsed(self):
        r = pcapview.packets("1-5-0")
        self.assertEqual(r["total"], 5)
        arp, ping = r["rows"][0], r["rows"][1]
        self.assertEqual((arp["no"], arp["proto"], arp["src"], arp["dst"]), (1, "ARP", "02:00:00:00:00:01", "ff:ff:ff:ff:ff:ff"))
        self.assertEqual((ping["proto"], ping["src"], ping["dst"], ping["len"]), ("ICMP", "10.0.0.1", "10.0.0.2", len(icmp_frame())))
        self.assertIn("Echo (ping) request", ping["info"])

    @need_tshark
    def test_filter_and_paging(self):
        icmp = pcapview.packets("1-5-0", flt="icmp")
        self.assertEqual((icmp["total"], [x["no"] for x in icmp["rows"]]), (3, [2, 3, 5]))
        page = pcapview.packets("1-5-0", offset=1, limit=2)
        self.assertEqual((page["total"], [x["no"] for x in page["rows"]]), (5, [2, 3]))
        self.assertEqual(pcapview.packets("1-5-0", offset=99)["rows"], [])

    @need_tshark
    def test_list_is_cached_until_the_file_changes(self):
        with patch.object(pcapview, "_run", wraps=pcapview._run) as run:
            pcapview.packets("1-5-0", flt="icmp")
            calls = run.call_count
            pcapview.packets("1-5-0", offset=1, flt="icmp")
            self.assertEqual(run.call_count, calls)
            write_pcap(self.pcap, [arp_frame()])
            self.assertEqual(pcapview.packets("1-5-0", flt="icmp")["total"], 0)
            self.assertGreater(run.call_count, calls)

    @need_tshark
    def test_packet_detail(self):
        d = pcapview.packet("1-5-0", 2)
        self.assertEqual([l["k"] for l in d["layers"]][:3], ["frame", "eth", "ip"])
        self.assertTrue(d["hex"].startswith("0000  "))
        self.assertIn("02 00 00 00 00 01", d["hex"])
        with self.assertRaises(core.Fail) as e:
            pcapview.packet("1-5-0", 99)
        self.assertEqual(e.exception.code, 404)
        with self.assertRaises(core.Fail) as e:
            pcapview.packet("1-5-0", "1;ls")
        self.assertEqual(e.exception.code, 400)


if __name__ == "__main__":
    unittest.main()

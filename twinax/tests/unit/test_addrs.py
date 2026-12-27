import os, re, socket, struct, sys, time, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
import twinaxnames

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
fake_core = types.ModuleType("core")
fake_core.EXTRA_ROUTES = {}
fake_core.need_lab = lambda user: user["lab"]
fake_core.lab_uuid = lambda lab, cookie: LAB
# the agents' tap names (core.parse_twinax_tap / core.twinax_taps), the lab's first 8 hex digits in each
fake_core.parse_twinax_tap = lambda name: (lambda m: m and (m.group(1), int(m.group(2), 16), int(m.group(3), 16)))(
    re.fullmatch(r"nt([0-9a-f]{8})([0-9a-f]{2})([0-9a-f]{2})", name))
fake_core.twinax_taps = lambda lab_id, node, ifid: [twinaxnames.tap(lab_id, node, ifid)]
with patch.dict(sys.modules, {"core": fake_core}), patch("threading.Thread.start"):
    import addrs

DEV = bytes.fromhex("aabbcc000001")
OTHER = bytes.fromhex("aabbcc000002")
BCAST = b"\xff" * 6
TAP = twinaxnames.tap(LAB, 2, 0)


def eth(dst, src, ethertype, payload):
    return dst + src + struct.pack(">H", ethertype) + payload


def arp(mac, ip, op=1):
    return eth(BCAST, mac, 0x0806, b"\x00\x01\x08\x00\x06\x04" + struct.pack(">H", op) + mac + socket.inet_aton(ip) + bytes(6) + socket.inet_aton("10.0.0.9"))


def ipv4(src_mac, src, dst, dst_mac=BCAST):
    hdr = bytes([0x45, 0, 0, 28, 0, 0, 0, 0, 64, 17, 0, 0]) + socket.inet_aton(src) + socket.inet_aton(dst)
    return eth(dst_mac, src_mac, 0x0800, hdr + bytes(8))


def ipv6(src_mac, src, dst="ff02::1", nxt=58, hop=255, icmp_type=135):
    hdr = struct.pack(">IHBB", 6 << 28, 8, nxt, hop) + socket.inet_pton(socket.AF_INET6, src) + socket.inet_pton(socket.AF_INET6, dst)
    return eth(bytes.fromhex("333300000001"), src_mac, 0x86DD, hdr + bytes([icmp_type, 0, 0, 0, 0, 0, 0, 0]))


class Learn(unittest.TestCase):
    def setUp(self):
        self.l = addrs.Learner()

    def feed(self, frame, name=TAP, pkttype=0, now=100.0):
        self.l.feed(name, pkttype, frame, now)

    def entry(self):
        return self.l.view(LAB).get("2", {}).get("0")

    def test_arp_sender_learned_and_probe_ignored(self):
        self.feed(arp(DEV, "0.0.0.0"))
        self.assertIsNone(self.entry())
        self.feed(arp(DEV, "10.0.1.2"))
        self.assertEqual(self.entry(), {"mac": "aa:bb:cc:00:00:01", "ipv4": ["10.0.1.2"], "ipv6": [], "at": {"10.0.1.2": 100.0}, "last_seen": 100.0})

    def test_arp_with_proxy_sender_mac_is_ignored(self):
        self.feed(arp(OTHER, "10.0.1.2")[:6] + DEV + arp(OTHER, "10.0.1.2")[12:])
        self.assertIsNone(self.entry())

    def test_ipv4_only_from_unforwardable_destinations(self):
        self.feed(ipv4(DEV, "10.0.1.2", "10.9.9.9", dst_mac=OTHER))
        self.assertIsNone(self.entry())
        self.feed(ipv4(DEV, "10.0.1.2", "224.0.0.5"))
        self.feed(ipv4(DEV, "10.0.1.3", "255.255.255.255"))
        self.feed(ipv4(DEV, "0.0.0.0", "255.255.255.255"))
        self.feed(ipv4(DEV, "224.0.0.5", "255.255.255.255"))
        self.assertEqual(sorted(self.entry()["ipv4"]), ["10.0.1.2", "10.0.1.3"])

    def test_ipv6_link_local_any_packet_global_only_ndp(self):
        self.feed(ipv6(DEV, "fe80::a8bb:ccff:fe00:1", dst="2001:db8::5", nxt=17, hop=64))
        self.feed(ipv6(DEV, "2001:db8::1"))
        self.feed(ipv6(DEV, "2001:db8::2", hop=64))
        self.feed(ipv6(DEV, "2001:db8::3", nxt=17))
        self.feed(ipv6(DEV, "::"))
        self.assertEqual(sorted(self.entry()["ipv6"]), ["2001:db8::1", "fe80::a8bb:ccff:fe00:1"])

    def test_direction_and_other_source_mac(self):
        self.feed(arp(DEV, "10.0.1.2"), pkttype=addrs.PACKET_OUTGOING, name=twinaxnames.tap(LAB, 2, 1))
        self.assertIsNone(self.l.view(LAB).get("2"))
        self.feed(arp(DEV, "10.0.1.2"))
        self.feed(arp(OTHER, "10.0.1.77"))
        self.assertEqual(self.entry()["ipv4"], ["10.0.1.2"])

    def test_only_twinax_taps_and_other_frames(self):
        self.feed(arp(DEV, "10.0.1.2"), name="eth0")
        self.feed(arp(DEV, "10.0.1.2"), name=TAP + "x")
        self.feed(arp(DEV, "10.0.1.2"), name="vunl1_2_0")                   # an EVE tap: no longer a device of twinax's
        self.feed(eth(BCAST, DEV, 0x88CC, bytes(40)))
        self.feed(arp(DEV, "10.0.1.2")[:30])
        self.assertEqual(self.l.taps, {})

    def test_cap_keeps_newest_eight(self):
        for i in range(12):
            self.feed(arp(DEV, f"10.0.0.{i + 1}"), now=100.0 + i)
        got = self.entry()["ipv4"]
        self.assertEqual(len(got), 8)
        self.assertEqual(got[0], "10.0.0.12")
        self.assertNotIn("10.0.0.1", got)

    def test_forgetting_and_lab_scope(self):
        self.feed(arp(DEV, "10.0.1.2"))
        self.assertEqual(self.l.view("1234abcd-0000-0000-0000-000000000000"), {})     # another lab's view
        self.l.sweep(110.0, {TAP})
        self.assertIsNotNone(self.entry())
        self.l.sweep(110.0, set())
        self.assertIsNone(self.entry())
        self.feed(arp(DEV, "10.0.1.2"))
        self.l.sweep(100.0 + addrs.TTL + 1, {TAP})
        self.assertIsNone(self.entry())

    def test_new_mac_after_device_went_quiet(self):
        self.feed(arp(DEV, "10.0.1.2"))
        self.feed(arp(OTHER, "10.0.1.3"), now=100.0 + addrs.TTL + 1)
        self.assertEqual(self.entry()["mac"], "aa:bb:cc:00:00:02")
        self.assertEqual(self.entry()["ipv4"], ["10.0.1.3"])

    def test_filter_program_shape(self):
        self.assertEqual(len(addrs.BPF), 6)
        for i, (code, jt, jf, k) in enumerate(addrs.BPF):
            if code == 0x15:
                self.assertEqual(i + 1 + jt, 5)

    def test_route(self):
        with patch.object(addrs, "LEARNER", self.l):
            self.feed(arp(DEV, "10.0.1.2"))
            out = addrs.r_addrs(types.SimpleNamespace(user={"lab": "/x.yaml", "tenant": 1}, cookie="c"))
        self.assertEqual(out["2"]["0"]["ipv4"], ["10.0.1.2"])


class Bench(unittest.TestCase):
    def test_10k_frames_per_second_is_cheap(self):
        frames = [(arp(DEV, "10.0.1.2"), (TAP, 0x0806, 0, 1, DEV)), (ipv4(DEV, "10.0.1.2", "224.0.0.5"), (TAP, 0x0800, 1, 1, DEV)),
                  (ipv6(DEV, "fe80::1"), (TAP, 0x86DD, 2, 1, DEV))]

        class Fake:
            n = 0

            def recvfrom(self, size):
                self.n += 1
                return frames[self.n % 3]

        learner, sock, count = addrs.Learner(), Fake(), 30000
        # the best of three rounds: the cost is the code's, not another job's on the same cores (read 0.285 once while a
        # bench ran beside the regression, 2026-11-28)
        cpu = float("inf")
        for _ in range(3):
            start = time.process_time()
            for _ in range(count):
                addrs.pump(sock, learner)
            cpu = min(cpu, time.process_time() - start)
        per_second = cpu / (count / 10000)
        print(f"\naddrs: {count} frames, {cpu * 1e6 / count:.1f} us/frame, {per_second * 100:.1f}% of one core at 10k frames/s")
        self.assertLess(per_second, 0.25)


if __name__ == "__main__":
    unittest.main()

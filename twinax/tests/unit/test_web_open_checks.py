"""Audit L-4, N-4 (2026-12-04): /web/open took the FIRST X-Forwarded-For value (the client's own word: Apache appends the
real address) as the only computer allowed through the forward; and the server's address on a lab network was checked
for its shape only, so a member's or the server's own address could be put on a lab bridge."""
import os, sys, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
with patch("os.makedirs"):                      # core makes its folders under /opt at import
    import core


class ClientIp(unittest.TestCase):
    def test_the_address_apache_appended_is_the_client(self):
        self.assertEqual(core.client_ip({"X-Forwarded-For": "6.6.6.6, 192.168.1.20"}), "192.168.1.20")
        self.assertEqual(core.client_ip({"X-Forwarded-For": "192.168.1.20"}), "192.168.1.20")
        self.assertEqual(core.client_ip({}), "")


class HostIp(unittest.TestCase):
    def ok(self, ip):
        return core.host_ip_ok(ip, here={"192.168.50.10", "172.29.129.254"}, members={"192.168.10.250"})

    def test_a_free_lab_address_is_taken(self):
        self.assertEqual(self.ok("10.0.0.250/24"), "")

    def test_the_servers_and_the_members_addresses_are_refused(self):
        self.assertIn("already uses", self.ok("192.168.50.10/24"))
        self.assertIn("machine of the cluster", self.ok("192.168.10.250/24"))

    def test_special_addresses_and_prefixes_are_refused(self):
        for bad in ("127.0.0.5/8", "169.254.1.1/16", "224.0.0.9/24", "0.0.0.0/8", "10.0.0.0/24", "10.0.0.255/24",
                    "10.0.0.250/32", "10.0.0.250/4", "300.1.1.1/24"):
            self.assertTrue(self.ok(bad), bad)


if __name__ == "__main__":
    unittest.main()

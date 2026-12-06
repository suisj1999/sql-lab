"""Tests for the request guards in :mod:`sql_lab.api.guards`.

These cover the host and origin checks that keep a rebound domain or a
cross-site page away from the API.
"""

from __future__ import annotations

import unittest

from sql_lab.api.guards import (
    host_allowed,
    is_loopback,
    same_origin,
    split_host_port,
)


class SplitHostPort(unittest.TestCase):
    """Parsing of a Host header or URL authority."""

    def test_host_and_port(self):
        self.assertEqual(split_host_port("127.0.0.1:8787"), ("127.0.0.1", 8787))

    def test_host_without_port(self):
        self.assertEqual(split_host_port("localhost"), ("localhost", None))

    def test_ipv6_brackets(self):
        self.assertEqual(split_host_port("[::1]:8787"), ("::1", 8787))

    def test_ipv6_without_brackets(self):
        self.assertEqual(split_host_port("::1"), ("::1", None))

    def test_lowercased(self):
        self.assertEqual(split_host_port("LocalHost:80"), ("localhost", 80))

    def test_unparseable_port(self):
        self.assertEqual(split_host_port("host:notaport"), ("host", None))


class IsLoopback(unittest.TestCase):
    """Detection of loopback addresses."""

    def test_ipv4_loopback(self):
        self.assertTrue(is_loopback("127.0.0.1"))
        self.assertTrue(is_loopback("127.5.6.7"))

    def test_ipv6_loopback(self):
        self.assertTrue(is_loopback("::1"))

    def test_ipv4_mapped_ipv6(self):
        self.assertTrue(is_loopback("::ffff:127.0.0.1"))

    def test_not_loopback(self):
        self.assertFalse(is_loopback("192.168.1.10"))
        self.assertFalse(is_loopback("8.8.8.8"))

    def test_not_an_address(self):
        self.assertFalse(is_loopback("evil.example.com"))


class HostAllowed(unittest.TestCase):
    """The rule that decides which Host headers are answered."""

    def test_localhost_and_loopback(self):
        self.assertTrue(host_allowed("localhost", "127.0.0.1"))
        self.assertTrue(host_allowed("127.0.0.1", "127.0.0.1"))
        self.assertTrue(host_allowed("::1", "127.0.0.1"))

    def test_rebound_domain_refused(self):
        self.assertFalse(host_allowed("evil.example.com", "127.0.0.1"))
        self.assertFalse(host_allowed("attacker.test", "127.0.0.1"))

    def test_bound_address_allowed(self):
        self.assertTrue(host_allowed("192.168.1.10", "192.168.1.10"))

    def test_other_address_refused_when_bound_to_loopback(self):
        self.assertFalse(host_allowed("192.168.1.10", "127.0.0.1"))

    def test_wildcard_bind_allows_literal_addresses_only(self):
        self.assertTrue(host_allowed("192.168.1.10", "0.0.0.0"))
        self.assertFalse(host_allowed("evil.example.com", "0.0.0.0"))

    def test_empty_host_refused(self):
        self.assertFalse(host_allowed("", "127.0.0.1"))


class SameOrigin(unittest.TestCase):
    """The rule that decides which origins may POST."""

    def test_no_origin_is_allowed(self):
        self.assertTrue(same_origin(None, "127.0.0.1:8787"))

    def test_matching_origin_is_allowed(self):
        self.assertTrue(same_origin("http://127.0.0.1:8787", "127.0.0.1:8787"))

    def test_different_host_is_refused(self):
        self.assertFalse(same_origin("http://evil.example.com", "127.0.0.1:8787"))

    def test_different_port_is_allowed(self):
        # Only the host is compared; the port is not part of the origin
        # check the browser's same-origin policy would make.
        self.assertTrue(same_origin("http://127.0.0.1:9999", "127.0.0.1:8787"))

    def test_non_http_scheme_is_refused(self):
        self.assertFalse(same_origin("file:///etc/passwd", "127.0.0.1:8787"))


if __name__ == "__main__":
    unittest.main()

"""Tests for the request guards in :mod:`sql_lab.api`.

These cover the host and origin checks that keep a rebound domain or a
cross-site page away from the API.
"""

from __future__ import annotations

import unittest

from sql_lab.api import _host_allowed, _is_loopback, _split_host_port


class SplitHostPort(unittest.TestCase):
    """Parsing of a Host header or URL authority."""

    def test_host_and_port(self):
        self.assertEqual(_split_host_port("127.0.0.1:8787"), ("127.0.0.1", 8787))

    def test_host_without_port(self):
        self.assertEqual(_split_host_port("localhost"), ("localhost", None))

    def test_ipv6_brackets(self):
        self.assertEqual(_split_host_port("[::1]:8787"), ("::1", 8787))

    def test_ipv6_without_brackets(self):
        self.assertEqual(_split_host_port("::1"), ("::1", None))

    def test_lowercased(self):
        self.assertEqual(_split_host_port("LocalHost:80"), ("localhost", 80))

    def test_unparseable_port(self):
        self.assertEqual(_split_host_port("host:notaport"), ("host", None))


class IsLoopback(unittest.TestCase):
    """Detection of loopback addresses."""

    def test_ipv4_loopback(self):
        self.assertTrue(_is_loopback("127.0.0.1"))
        self.assertTrue(_is_loopback("127.5.6.7"))

    def test_ipv6_loopback(self):
        self.assertTrue(_is_loopback("::1"))

    def test_ipv4_mapped_ipv6(self):
        self.assertTrue(_is_loopback("::ffff:127.0.0.1"))

    def test_not_loopback(self):
        self.assertFalse(_is_loopback("192.168.1.10"))
        self.assertFalse(_is_loopback("8.8.8.8"))

    def test_not_an_address(self):
        self.assertFalse(_is_loopback("evil.example.com"))


class HostAllowed(unittest.TestCase):
    """The rule that decides which Host headers are answered."""

    def test_localhost_and_loopback(self):
        self.assertTrue(_host_allowed("localhost", "127.0.0.1"))
        self.assertTrue(_host_allowed("127.0.0.1", "127.0.0.1"))
        self.assertTrue(_host_allowed("::1", "127.0.0.1"))

    def test_rebound_domain_refused(self):
        self.assertFalse(_host_allowed("evil.example.com", "127.0.0.1"))
        self.assertFalse(_host_allowed("attacker.test", "127.0.0.1"))

    def test_bound_address_allowed(self):
        self.assertTrue(_host_allowed("192.168.1.10", "192.168.1.10"))

    def test_other_address_refused_when_bound_to_loopback(self):
        self.assertFalse(_host_allowed("192.168.1.10", "127.0.0.1"))

    def test_wildcard_bind_allows_literal_addresses_only(self):
        self.assertTrue(_host_allowed("192.168.1.10", "0.0.0.0"))
        self.assertFalse(_host_allowed("evil.example.com", "0.0.0.0"))

    def test_empty_host_refused(self):
        self.assertFalse(_host_allowed("", "127.0.0.1"))


if __name__ == "__main__":
    unittest.main()

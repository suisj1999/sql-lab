"""Request guards.

These are the pure functions that decide whether a request is allowed to
talk to the server: the ``Host`` header has to name this machine, and a
browser-initiated POST has to come from this origin. They take plain
strings and are unit tested in ``tests/test_api.py``.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

WILDCARD_BINDS = {"0.0.0.0", "::", ""}


def split_host_port(value: str) -> tuple[str, int | None]:
    """Split a ``Host`` header or URL authority into host and port.

    Args:
        value: The raw authority, for example ``127.0.0.1:8787`` or
            ``[::1]:8787``.

    Returns:
        A ``(host, port)`` tuple. The host is lower-cased; the port is
        ``None`` when absent or unparseable.
    """
    value = value.strip()
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return value.lower(), None
        host = value[1:end]
        rest = value[end + 1:]
        raw_port = rest[1:] if rest.startswith(":") else ""
    elif value.count(":") == 1:
        host, _, raw_port = value.partition(":")
    else:
        host, raw_port = value, ""
    try:
        port = int(raw_port) if raw_port else None
    except ValueError:
        port = None
    return host.lower(), port


def is_loopback(host: str) -> bool:
    """Report whether a host string is a loopback IP address.

    Args:
        host: A bare host, without brackets or port.

    Returns:
        True for loopback addresses, including IPv4-mapped IPv6 forms.
    """
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        mapped = addr.ipv4_mapped
        if mapped is not None:
            return mapped.is_loopback
    return addr.is_loopback


def host_allowed(host: str, bound_host: str) -> bool:
    """Decide whether a ``Host`` header may talk to this server.

    Only loopback names, loopback addresses and the address the server is
    actually bound to are accepted. Public DNS names are refused even when
    they resolve to this machine, which is what stops a rebound domain from
    reaching the API.

    Args:
        host: The hostname from the ``Host`` header, lower-cased.
        bound_host: The address the server was bound to.

    Returns:
        True if the host is acceptable.
    """
    if host == "localhost" or is_loopback(host):
        return True
    try:
        if ipaddress.ip_address(host) == ipaddress.ip_address(bound_host):
            return True
    except ValueError:
        pass
    if bound_host in WILDCARD_BINDS:
        # Deliberately exposed to the network: accept any literal address so
        # the machine stays reachable, but still refuse DNS names.
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False
    return False


def same_origin(origin: str | None, request_host: str | None) -> bool:
    """Report whether a browser-initiated POST came from this origin.

    Args:
        origin: The ``Origin`` header, or None for a non-browser client.
        request_host: The ``Host`` header of the request.

    Returns:
        True when there is no ``Origin`` header, or the origin names the
        same host as the request.
    """
    if not origin:
        return True
    parsed = urlparse(origin)
    if parsed.scheme not in ("http", "https"):
        return False
    origin_host, _ = split_host_port(parsed.netloc)
    host, _ = split_host_port(request_host or "")
    return origin_host == host

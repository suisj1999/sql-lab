"""Writing responses.

Every response carries the same security headers. The content type of a
static file comes from an explicit table rather than the system MIME
database: the server sends ``X-Content-Type-Options: nosniff``, so a
mis-detected JavaScript type would make the browser refuse to load the
whole ES module graph.
"""

from __future__ import annotations

import datetime
import decimal
import json
import mimetypes
from pathlib import Path
from typing import Any

# The frontend loads no external resource and sets no inline style, so the
# policy can stay strict.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}

# Content types for the assets the frontend loads. JavaScript is spelled
# out rather than guessed: a browser refuses a module served as
# ``application/octet-stream``.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
}


def content_type(path: Path) -> str:
    """Return the ``Content-Type`` header value for a static file.

    Args:
        path: The file being served.

    Returns:
        The content type. Extensions outside the table fall back to the
        system MIME database.
    """
    known = CONTENT_TYPES.get(path.suffix.lower())
    if known:
        return known
    guessed = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    if guessed.startswith("text/") or guessed in ("application/javascript",
                                                  "application/json"):
        return guessed + "; charset=utf-8"
    return guessed


def jsonable(value: Any) -> Any:
    """Coerce a database value into something JSON can encode.

    Args:
        value: Any value from a result set.

    Returns:
        The value, with Decimal, date/time and bytes types converted to
        strings and containers converted recursively.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    return str(value)


def send_security_headers(handler) -> None:
    """Write the standard security headers onto the response."""
    for name, value in SECURITY_HEADERS.items():
        handler.send_header(name, value)


def send_json(handler, data: Any, status: int = 200) -> None:
    """Send a JSON response with no-store caching.

    Args:
        handler: The request handler.
        data: The body, JSON-encoded.
        status: The HTTP status.
    """
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    send_security_headers(handler)
    handler.end_headers()
    handler.wfile.write(body)


def send_static(handler, path: Path) -> None:
    """Send a file from the static directory, or a 404 if it is missing.

    Args:
        handler: The request handler.
        path: The file to send.
    """
    if not path.is_file():
        send_json(handler, {"error": "File not found"}, 404)
        return
    body = path.read_bytes()
    handler.send_response(200)
    handler.send_header("Content-Type", content_type(path))
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    send_security_headers(handler)
    handler.end_headers()
    handler.wfile.write(body)


def start_stream(handler) -> None:
    """Send the headers of a server-sent event response.

    The stream is the one response that cannot carry a ``Content-Length``,
    so the connection is closed instead of kept alive.
    """
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Connection", "close")
    handler.send_header("X-Accel-Buffering", "no")
    send_security_headers(handler)
    handler.end_headers()
    handler.close_connection = True


def send_event(handler, event: str, data: dict[str, Any]) -> None:
    """Write one server-sent event frame and flush it.

    Args:
        handler: The request handler.
        event: The event name, for example ``delta`` or ``done``.
        data: The event payload.
    """
    body = json.dumps(data, ensure_ascii=False)
    handler.wfile.write(f"event: {event}\ndata: {body}\n\n".encode("utf-8"))
    handler.wfile.flush()

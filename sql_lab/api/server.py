"""The HTTP server.

The handler does three things: enforce the request guards, route the
request, and write the response. Everything else lives in the modules
around it.
"""

from __future__ import annotations

import json
import logging
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..config import PROJECT_ROOT, ensure_default_connection
from .actions import stream_events
from .errors import error_body, error_status
from .guards import host_allowed, same_origin, split_host_port
from .responses import send_event, send_json, send_static, start_stream
from .routes import STREAM_ROUTES, handle_api

logger = logging.getLogger("sql_lab.api")

STATIC_DIR = PROJECT_ROOT / "static"

# The largest request body the server accepts.
MAX_BODY_BYTES = 1 << 20


class Handler(BaseHTTPRequestHandler):
    """Request handler serving the JSON API, SSE streams and static files."""

    server_version = "SQLLab/1.0"
    protocol_version = "HTTP/1.1"

    def version_string(self) -> str:
        """Return the server banner without disclosing the Python version."""
        return self.server_version

    def log_message(self, fmt, *args):  # noqa: A003
        """Write an access log line to the server log."""
        logger.info("%s %s", self.address_string(), fmt % args)

    # -- Request guards --

    def _host_ok(self) -> bool:
        """Check that the ``Host`` header names this server.

        Returns:
            True if the host is a loopback name, a loopback address, or the
            address the server is bound to.
        """
        host, _ = split_host_port(self.headers.get("Host") or "")
        if not host:
            return False
        return host_allowed(host, self.server.server_address[0])

    def _same_origin(self) -> bool:
        """Check that a browser-initiated POST came from this origin.

        Returns:
            True if there is no ``Origin`` header (a non-browser client) or
            the origin names the same host as the request.
        """
        return same_origin(self.headers.get("Origin"), self.headers.get("Host"))

    def _reject_request(self, reason: str) -> bool:
        """Send a 403 for a request that fails a guard.

        Args:
            reason: A short explanation shown to the client.

        Returns:
            True, so callers can ``return self._reject_request(...)``.
        """
        send_json(self, {"error": reason}, 403)
        return True

    # -- Request dispatch --

    def do_GET(self) -> None:  # noqa: N802
        """Route GET requests to the API or to the static files."""
        if not self._host_ok():
            self._reject_request("This server only answers requests addressed to it by name.")
            return
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/"):
            self._dispatch(path, "GET", parse_qs(parsed.query), {})
            return
        if path in ("/", "/index.html"):
            send_static(self, STATIC_DIR / "index.html")
            return
        rel = path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if STATIC_DIR.resolve() in target.parents:
            send_static(self, target)
            return
        send_json(self, {"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802
        """Route POST requests to an SSE stream or to the JSON API."""
        if not self._host_ok():
            self._reject_request("This server only answers requests addressed to it by name.")
            return
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            self._reject_request("Cross-site requests are not allowed.")
            return
        if not self._same_origin():
            self._reject_request("Cross-origin requests are not allowed.")
            return
        parsed = urlparse(self.path)
        length = self._content_length()
        if length > MAX_BODY_BYTES:
            send_json(self, {"error": "Request body is too large"}, 413)
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            send_json(self, {"error": "Request body is not valid JSON"}, 400)
            return
        action = STREAM_ROUTES.get(parsed.path)
        if action:
            self._dispatch_stream(action, payload)
            return
        self._dispatch(parsed.path, "POST", parse_qs(parsed.query), payload)

    def _content_length(self) -> int:
        """Return the length of the request body, or 0 when it is absent.

        Returns:
            The body length, clamped at zero for a malformed header.
        """
        try:
            return max(0, int(self.headers.get("Content-Length") or 0))
        except ValueError:
            return 0

    def _dispatch(self, path: str, method: str, query, payload) -> None:
        """Run an API handler and translate exceptions into JSON errors."""
        try:
            data = handle_api(path, method, query, payload,
                              getattr(self.server, "started_at", 0.0))
            send_json(self, data)
        except Exception as exc:  # noqa: BLE001
            status = error_status(exc)
            if status >= 500:
                logger.exception("Unhandled error for %s %s", method, path)
            else:
                logger.info("%s %s failed: %s", method, path, exc)
            send_json(self, error_body(exc), status)

    def _dispatch_stream(self, action, payload) -> None:
        """Stream a model response as SSE, then emit a final ``done`` event.

        Args:
            action: One of the model-backed actions.
            payload: The parsed JSON body.

        Emits ``delta`` frames while the model produces text, then a ``done``
        frame whose shape matches the non-streaming endpoint, or an
        ``error`` frame if anything fails.
        """
        start_stream(self)
        try:
            for event, data in stream_events(action, payload):
                send_event(self, event, data)
        except (BrokenPipeError, ConnectionResetError):
            # The browser closed the tab; there is nobody left to tell.
            return


def serve(host: str = "127.0.0.1", port: int = 8787) -> None:
    """Start the HTTP server and block until interrupted.

    Args:
        host: The interface to bind.
        port: The port to listen on.
    """
    ensure_default_connection()
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.started_at = time.time()
    print(f"SQL Lab running at http://{host}:{port}")
    print_startup_summary()
    print("Press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()


def print_startup_summary() -> None:
    """Print a one-shot summary of the configuration."""
    from ..selfcheck import summary
    for line in summary():
        print(line)

"""HTTP API.

Built on the standard library's ``http.server``. This is a single-user local
tool, so a web framework would cost a dependency without buying anything.
"""

from __future__ import annotations

import datetime
import decimal
import ipaddress
import json
import mimetypes
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import config, prompts, safety
from .dialects import get_dialect
from .llm import LLMError, complete, extract_sql, llm_status, stream_complete

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# Streaming endpoints: path -> action.
STREAM_PATHS = {
    "/api/generate/stream": "generate",
    "/api/optimize/stream": "optimize",
    "/api/explain/stream": "explain",
}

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

WILDCARD_BINDS = {"0.0.0.0", "::", ""}


def _split_host_port(value: str) -> tuple[str, int | None]:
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


def _is_loopback(host: str) -> bool:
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


def _host_allowed(host: str, bound_host: str) -> bool:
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
    if host == "localhost" or _is_loopback(host):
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


class ApiError(Exception):
    """An error to report to the client with a specific status."""

    def __init__(self, message: str, status: int = 400, raw: str | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.raw = raw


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


def _resolve_dialect(payload: dict[str, Any]):
    """Look up the connection and instantiate its dialect.

    Args:
        payload: The request body, containing ``conn_id``.

    Returns:
        A ``(connection, dialect)`` tuple.

    Raises:
        KeyError: If ``conn_id`` is unknown.
        ValueError: If the connection's kind has no dialect.
    """
    conn = config.get_connection(payload.get("conn_id", ""))
    dialect = get_dialect(conn.get("kind", ""))
    return conn, dialect


def _schema_for(conn: dict[str, Any], dialect, database: str,
                selected: list[str]) -> str:
    """Introspect the database and serialise it for the model.

    Args:
        conn: The connection mapping.
        dialect: The dialect instance for that connection.
        database: The database to introspect.
        selected: Table names the user ticked.

    Returns:
        The schema context string.
    """
    tables = dialect.introspect(conn, database)
    return prompts.build_schema_context(tables, selected)


def _prepare_prompt(action: str, payload: dict[str, Any]):
    """Assemble the prompt for one of the three model actions.

    Shared by the streaming and non-streaming paths so both stay in sync.

    Args:
        action: One of ``generate``, ``optimize`` or ``explain``.
        payload: The request body.

    Returns:
        A ``(system_prompt, user_message, selected_tables)`` tuple.

    Raises:
        ApiError: If the required input for the action is missing.
    """
    conn, dialect = _resolve_dialect(payload)
    database = payload.get("database") or conn.get("database") or ""
    kind = conn.get("kind", "")

    if action == "generate":
        question = (payload.get("question") or "").strip()
        if not question:
            raise ApiError("Describe your business requirement first.")
        selected = payload.get("tables") or []
        context = _schema_for(conn, dialect, database, selected)
        user = prompts.build_generate_user(
            question, context, kind, payload.get("notes") or "",
        )
        return prompts.GENERATE_SYSTEM, user, selected

    sql = (payload.get("sql") or "").strip()
    if not sql:
        raise ApiError("Paste the SQL you want processed first.")
    selected = payload.get("tables") or safety.find_referenced_tables(sql)
    context = _schema_for(conn, dialect, database, selected)
    if action == "optimize":
        return (prompts.OPTIMIZE_SYSTEM,
                prompts.build_optimize_user(sql, context, kind),
                selected)
    return prompts.EXPLAIN_SYSTEM, prompts.build_explain_user(sql, context, kind), selected


def handle_api(path: str, method: str, query: dict[str, list[str]],
               payload: dict[str, Any]) -> dict[str, Any]:
    """Dispatch a non-streaming API request.

    Args:
        path: The request path.
        method: The HTTP method.
        query: Parsed query string parameters.
        payload: The parsed JSON body.

    Returns:
        The JSON-serialisable response body.

    Raises:
        ApiError: For a malformed request or an unknown route.
        safety.UnsafeStatement: If the SQL fails read-only validation.
        LLMError: If a model call fails.
    """
    if path == "/api/connections" and method == "GET":
        return {"connections": config.public_connections(),
                "llm": llm_status(),
                "max_detailed_chars": prompts.MAX_DETAILED_CHARS}

    if path == "/api/connections" and method == "POST":
        if not payload.get("name") or not payload.get("kind"):
            raise ApiError("A connection needs both name and kind fields")
        return {"connection": config.upsert_connection(payload)}

    if path == "/api/connections/delete" and method == "POST":
        config.delete_connection(payload.get("conn_id", ""))
        return {"ok": True}

    if path == "/api/settings" and method == "GET":
        return {"settings": config.load_settings(), "llm": llm_status()}

    if path == "/api/settings" and method == "POST":
        return {"settings": config.save_settings(payload)}

    if path == "/api/databases" and method == "GET":
        conn = config.get_connection((query.get("conn_id") or [""])[0])
        dialect = get_dialect(conn.get("kind", ""))
        return {
            "databases": dialect.list_databases(conn),
            "schemas": dialect.list_schemas(conn, conn.get("database") or ""),
        }

    if path == "/api/schema" and method == "POST":
        conn, dialect = _resolve_dialect(payload)
        database = payload.get("database") or conn.get("database") or ""
        tables = dialect.introspect(conn, database, payload.get("schema"))
        return {
            "database": database,
            "tables": [t.to_dict() for t in tables],
        }

    if path == "/api/generate" and method == "POST":
        system, user, _ = _prepare_prompt("generate", payload)
        text = complete(system, user)
        sql = extract_sql(text)
        if not sql:
            raise ApiError(
                "The model returned no parseable SQL. Rephrase and try again.", 502, raw=text
            )
        used = safety.find_referenced_tables(sql)
        return {"sql": sql, "raw": text, "used_tables": used}

    if path == "/api/optimize" and method == "POST":
        system, user, selected = _prepare_prompt("optimize", payload)
        text = complete(system, user)
        rewritten = extract_sql(text)
        return {
            "report": text,
            "sql": rewritten or (payload.get("sql") or ""),
            "rewritten": bool(rewritten),
            "used_tables": selected,
        }

    if path == "/api/explain" and method == "POST":
        system, user, _ = _prepare_prompt("explain", payload)
        return {"report": complete(system, user)}

    if path == "/api/plan" and method == "POST":
        conn, dialect = _resolve_dialect(payload)
        database = payload.get("database") or conn.get("database") or ""
        sql = safety.check_readonly(payload.get("sql") or "")
        return {"plan": dialect.explain(conn, database, sql)}

    if path == "/api/run" and method == "POST":
        conn, dialect = _resolve_dialect(payload)
        database = payload.get("database") or conn.get("database") or ""
        max_rows = int(payload.get("max_rows") or config.load_settings()["max_rows"])
        sql = safety.check_readonly(payload.get("sql") or "", max_rows)
        result = dialect.run(conn, database, sql, max_rows)
        return {
            "sql": sql,
            "columns": result.columns,
            "rows": [[jsonable(v) for v in row] for row in result.rows],
            "row_count": result.row_count,
            "elapsed_ms": round(result.elapsed_ms, 1),
            "truncated": result.truncated,
        }

    raise ApiError(f"Unknown endpoint: {method} {path}", 404)


class Handler(BaseHTTPRequestHandler):
    """Request handler serving the JSON API, SSE streams and static files."""

    server_version = "SQLLab/1.0"
    protocol_version = "HTTP/1.1"

    def version_string(self) -> str:
        """Return the server banner without disclosing the Python version."""
        return self.server_version

    def log_message(self, fmt, *args):  # noqa: A003
        """Write an access log line to stdout."""
        print(f"[{self.log_date_time_string()}] {fmt % args}", flush=True)

    # -- Request guards --

    def _host_ok(self) -> bool:
        """Check that the ``Host`` header names this server.

        Returns:
            True if the host is a loopback name, a loopback address, or the
            address the server is bound to.
        """
        host, _ = _split_host_port(self.headers.get("Host") or "")
        if not host:
            return False
        bound_host = self.server.server_address[0]
        return _host_allowed(host, bound_host)

    def _same_origin(self) -> bool:
        """Check that a browser-initiated POST came from this origin.

        Returns:
            True if there is no ``Origin`` header (a non-browser client) or
            the origin names the same host as the request.
        """
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urlparse(origin)
        if parsed.scheme not in ("http", "https"):
            return False
        origin_host, _ = _split_host_port(parsed.netloc)
        request_host, _ = _split_host_port(self.headers.get("Host") or "")
        return origin_host == request_host

    def _reject_request(self, reason: str) -> bool:
        """Send a 403 for a request that fails a guard.

        Args:
            reason: A short explanation shown to the client.

        Returns:
            True, so callers can ``return self._reject_request(...)``.
        """
        self._send_json({"error": reason}, 403)
        return True

    # -- Response helpers --

    def _send_security_headers(self) -> None:
        """Write the standard security headers onto the response."""
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)

    def _send_json(self, data: Any, status: int = 200) -> None:
        """Send a JSON response with no-store caching."""
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, path: Path) -> None:
        """Send a file from the static directory, or a 404 if it is missing."""
        if not path.is_file():
            self._send_json({"error": "File not found"}, 404)
            return
        body = path.read_bytes()
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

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
            self._send_static(STATIC_DIR / "index.html")
            return
        rel = path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if STATIC_DIR.resolve() in target.parents:
            self._send_static(target)
            return
        self._send_json({"error": "not found"}, 404)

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
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            self._send_json({"error": "Request body is not valid JSON"}, 400)
            return
        action = STREAM_PATHS.get(parsed.path)
        if action:
            self._dispatch_stream(action, payload)
            return
        self._dispatch(parsed.path, "POST", parse_qs(parsed.query), payload)

    def _dispatch(self, path: str, method: str, query, payload) -> None:
        """Run an API handler and translate exceptions into JSON errors."""
        try:
            data = handle_api(path, method, query, payload)
            self._send_json(data)
        except ApiError as exc:
            body = {"error": exc.message}
            if exc.raw:
                body["raw"] = exc.raw
            self._send_json(body, exc.status)
        except safety.UnsafeStatement as exc:
            self._send_json({"error": str(exc), "code": "unsafe"}, 400)
        except LLMError as exc:
            self._send_json({"error": str(exc), "code": "llm"}, 502)
        except KeyError as exc:
            self._send_json({"error": str(exc).strip("'")}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send_json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    # -- SSE streaming responses --

    def _sse_send(self, event: str, data: dict[str, Any]) -> None:
        """Write one server-sent event frame and flush it."""
        body = json.dumps(data, ensure_ascii=False)
        self.wfile.write(f"event: {event}\ndata: {body}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _dispatch_stream(self, action: str, payload: dict[str, Any]) -> None:
        """Stream a model response as SSE, then emit a final ``done`` event.

        Args:
            action: One of ``generate``, ``optimize`` or ``explain``.
            payload: The parsed JSON body.

        Emits ``delta`` frames while the model produces text, then a ``done``
        frame whose shape matches the non-streaming endpoint, or an ``error``
        frame if anything fails.
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self._send_security_headers()
        self.end_headers()
        self.close_connection = True

        try:
            system, user, selected = _prepare_prompt(action, payload)
        except Exception as exc:  # noqa: BLE001
            self._sse_send("error", {"error": str(exc)})
            return

        pieces: list[str] = []
        try:
            for piece in stream_complete(system, user):
                pieces.append(piece)
                self._sse_send("delta", {"text": piece})
        except (BrokenPipeError, ConnectionResetError):
            # The browser cancelled or closed the page; nothing to report.
            return
        except LLMError as exc:
            self._sse_send("error", {"error": str(exc), "raw": "".join(pieces)})
            return
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._sse_send("error", {"error": f"{type(exc).__name__}: {exc}"})
            return

        text = "".join(pieces)
        try:
            if action == "generate":
                sql = extract_sql(text)
                if not sql:
                    self._sse_send("error", {
                        "error": "The model returned no parseable SQL. Rephrase and try again.",
                        "raw": text,
                    })
                    return
                self._sse_send("done", {
                    "sql": sql,
                    "raw": text,
                    "used_tables": safety.find_referenced_tables(sql),
                })
            elif action == "optimize":
                rewritten = extract_sql(text)
                self._sse_send("done", {
                    "report": text,
                    "sql": rewritten or (payload.get("sql") or ""),
                    "rewritten": bool(rewritten),
                    "used_tables": selected,
                })
            else:
                self._sse_send("done", {"report": text})
        except (BrokenPipeError, ConnectionResetError):
            return


def serve(host: str = "127.0.0.1", port: int = 8787) -> None:
    """Start the HTTP server and block until interrupted.

    Args:
        host: The interface to bind.
        port: The port to listen on.
    """
    config.ensure_default_connection()
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"SQL Lab running at http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()

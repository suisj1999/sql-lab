"""One function per API endpoint.

Every handler takes a :class:`Request` and returns a JSON-serialisable
body. Nothing here writes to the socket — that is the transport layer's
job, which keeps the handlers testable on their own.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from .. import config, prompts, safety
from ..dialects import DIALECTS
from ..llm import llm_status
from .errors import ApiError
from .responses import jsonable
from .target import resolve_connection, resolve_target


@dataclass(frozen=True)
class Request:
    """One API request, already parsed.

    Attributes:
        method: The HTTP method.
        path: The request path.
        query: The parsed query string.
        payload: The parsed JSON body.
        started_at: When the server started, for the uptime report.
    """

    method: str
    path: str
    query: dict[str, list[str]]
    payload: dict[str, Any]
    started_at: float = 0.0


def list_connections(request: Request) -> dict[str, Any]:
    """List the stored connections and the model status.

    Args:
        request: The request.

    Returns:
        The connections without their passwords, the model status and the
        schema context budget.
    """
    return {
        "connections": config.public_connections(),
        "llm": llm_status(),
        "max_detailed_chars": prompts.MAX_DETAILED_CHARS,
    }


def create_connection(request: Request) -> dict[str, Any]:
    """Store a new connection, or update the one it replaces.

    Args:
        request: The request.

    Returns:
        The stored connection, without its password.

    Raises:
        ApiError: If the name or the kind is missing.
    """
    payload = request.payload
    if not payload.get("name") or not payload.get("kind"):
        raise ApiError("A connection needs both name and kind fields",
                       400, code="bad_request")
    return {"connection": config.upsert_connection(payload)}


def delete_connection(request: Request) -> dict[str, Any]:
    """Remove a stored connection.

    Args:
        request: The request.

    Returns:
        A confirmation body.
    """
    config.delete_connection(request.payload.get("conn_id", ""))
    return {"ok": True}


def get_settings(request: Request) -> dict[str, Any]:
    """Return the effective settings and the model status.

    Args:
        request: The request.

    Returns:
        The merged settings and the model status.
    """
    return {"settings": config.load_settings(), "llm": llm_status()}


def put_settings(request: Request) -> dict[str, Any]:
    """Persist settings and return the merged result.

    Args:
        request: The request.

    Returns:
        The settings as reloaded from disk.
    """
    return {"settings": config.save_settings(request.payload)}


def list_databases(request: Request) -> dict[str, Any]:
    """List the databases and schemas reachable through a connection.

    Args:
        request: The request, carrying ``conn_id`` in the query string.

    Returns:
        The database and schema names.

    Raises:
        ApiError: If the connection is unknown.
    """
    conn_id = (request.query.get("conn_id") or [""])[0]
    conn, dialect = resolve_connection(conn_id)
    return {
        "databases": dialect.list_databases(conn),
        "schemas": dialect.list_schemas(conn, conn.get("database") or ""),
    }


def get_schema(request: Request) -> dict[str, Any]:
    """Introspect the tables of a database.

    Args:
        request: The request.

    Returns:
        The tables with their columns.

    Raises:
        ApiError: If the connection is unknown.
    """
    target = resolve_target(request.payload)
    tables = target.dialect.introspect(
        target.connection, target.database, request.payload.get("schema"),
    )
    return {
        "database": target.database,
        "tables": [table.to_dict() for table in tables],
    }


def get_health(request: Request) -> dict[str, Any]:
    """Report whether the server is ready to serve requests.

    Args:
        request: The request.

    Returns:
        The server status, its uptime, the model status, the number of
        stored connections and the available dialects.
    """
    llm = llm_status()
    started = request.started_at or time.time()
    return {
        "status": "ok",
        "uptime_s": round(max(0.0, time.time() - started), 1),
        "llm": {
            "configured": llm["configured"],
            "model": llm["model"],
            "base_url": llm["base_url"],
        },
        "connections": len(config.load_connections()),
        "dialects": sorted(DIALECTS),
    }


def run_query(request: Request) -> dict[str, Any]:
    """Run a read-only statement and return the result set.

    The row cap is the smaller of what the client asked for and what the
    configuration allows, so a request cannot lift the read-only boundary.

    Args:
        request: The request.

    Returns:
        The columns, the rows and the run statistics.

    Raises:
        ApiError: If the connection is unknown.
        safety.UnsafeStatement: If the statement fails read-only validation.
    """
    target = resolve_target(request.payload)
    configured = int(config.load_settings()["max_rows"])
    requested = int(request.payload.get("max_rows") or configured)
    max_rows = max(1, min(requested, configured))
    sql = safety.check_readonly(request.payload.get("sql") or "", max_rows)
    result = target.dialect.run(target.connection, target.database, sql, max_rows)
    return {
        "sql": sql,
        "columns": result.columns,
        "rows": [[jsonable(value) for value in row] for row in result.rows],
        "row_count": result.row_count,
        "elapsed_ms": round(result.elapsed_ms, 1),
        "truncated": result.truncated,
    }


def get_plan(request: Request) -> dict[str, Any]:
    """Return the execution plan of a statement.

    Args:
        request: The request.

    Returns:
        The plan, rendered as text.

    Raises:
        ApiError: If the connection is unknown.
        safety.UnsafeStatement: If the statement fails read-only validation.
    """
    target = resolve_target(request.payload)
    sql = safety.check_readonly(request.payload.get("sql") or "")
    return {"plan": target.dialect.explain(target.connection, target.database, sql)}

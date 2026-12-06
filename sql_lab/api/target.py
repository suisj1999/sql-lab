"""Resolving the database a request is aimed at.

Both the model actions and the plain endpoints need to turn a connection id
into a live dialect, so the lookup lives here rather than in either.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .. import config
from ..dialects import get_dialect
from .errors import ApiError


@dataclass(frozen=True)
class Target:
    """The database a request is aimed at.

    Attributes:
        connection: The stored connection mapping.
        dialect: The dialect instance for that connection.
        database: The database to read or run against.
    """

    connection: dict[str, Any]
    dialect: Any
    database: str


def resolve_connection(conn_id: str) -> tuple[dict[str, Any], Any]:
    """Look up a connection and its dialect by id.

    Args:
        conn_id: The connection identifier.

    Returns:
        A ``(connection, dialect)`` tuple.

    Raises:
        ApiError: If the connection is unknown, or its kind has no dialect.
    """
    try:
        conn = config.get_connection(conn_id)
    except KeyError as exc:
        raise ApiError(f"Connection not found: {conn_id}", 404, code="not_found") from exc
    try:
        dialect = get_dialect(conn.get("kind", ""))
    except ValueError as exc:
        raise ApiError(str(exc), 400, code="bad_request") from exc
    return conn, dialect


def resolve_target(payload: dict[str, Any]) -> Target:
    """Look up the connection, dialect and database a request is aimed at.

    Args:
        payload: The request body, carrying ``conn_id`` and ``database``.

    Returns:
        The resolved target.

    Raises:
        ApiError: If the connection is unknown, or its kind has no dialect.
    """
    conn, dialect = resolve_connection(payload.get("conn_id", ""))
    database = payload.get("database") or conn.get("database") or ""
    return Target(conn, dialect, database)

"""Connection, schema introspection and read-only execution per database dialect."""

from __future__ import annotations

from .base import Column, Dialect, Table
from .mysql import MySQLDialect
from .postgres import PostgresDialect
from .sqlite import SQLiteDialect

DIALECTS = {
    "postgres": PostgresDialect,
    "mysql": MySQLDialect,
    "sqlite": SQLiteDialect,
}


def get_dialect(kind: str) -> Dialect:
    """Instantiate the dialect for a connection kind.

    Args:
        kind: One of ``postgres``, ``mysql`` or ``sqlite``.

    Returns:
        A fresh dialect instance.

    Raises:
        ValueError: If the kind has no registered dialect.
    """
    try:
        return DIALECTS[kind]()
    except KeyError:
        raise ValueError(f"Unsupported dialect: {kind}") from None


__all__ = [
    "Column",
    "Dialect",
    "Table",
    "DIALECTS",
    "get_dialect",
]

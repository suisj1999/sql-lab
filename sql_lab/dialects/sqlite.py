"""SQLite dialect.

Read-only access is enforced by the connection URI's ``mode=ro``; writes are
rejected by the driver itself.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import quote

from .base import Column, Dialect, Table


class SQLiteDialect(Dialect):
    """Read-only access to a SQLite database file."""

    kind = "sqlite"
    label = "SQLite"

    def connect(self, conn: dict[str, Any], database: str | None = None):
        """Open a database file in read-only mode.

        Args:
            conn: The connection mapping.
            database: Path to the database file, defaulting to the
                connection's own ``database``.

        Returns:
            A sqlite3 connection opened through a ``mode=ro`` URI.

        Raises:
            FileNotFoundError: If the path is not an existing file.
        """
        path = database or conn.get("database") or ""
        path = os.path.expanduser(path)
        if not os.path.isfile(path):
            raise FileNotFoundError(f"SQLite file not found: {path}")
        uri = "file:" + quote(path) + "?mode=ro"
        sqlite_conn = sqlite3.connect(uri, uri=True, timeout=10)
        sqlite_conn.row_factory = None
        return sqlite_conn

    def list_databases(self, conn: dict[str, Any]) -> list[str]:
        """Return the files registered on this connection.

        A SQLite connection maps to one file, so this returns the configured
        path plus any extra entries in ``files``.

        Args:
            conn: The connection mapping.

        Returns:
            Expanded file paths.
        """
        files = conn.get("files") or []
        if conn.get("database"):
            files = [conn["database"], *files]
        return [os.path.expanduser(f) for f in files]

    def introspect(self, conn: dict[str, Any], database: str,
                   schema: str | None = None) -> list[Table]:
        """Read tables and views from ``sqlite_master`` and PRAGMAs.

        Args:
            conn: The connection mapping.
            database: Path to the database file.
            schema: Ignored; SQLite has no schema level.

        Returns:
            The tables with columns, keys and foreign keys populated. Row
            counts are exact rather than estimated.
        """
        sqlite_conn = self.connect(conn, database)
        try:
            tables: list[Table] = []
            rows = sqlite_conn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            ).fetchall()
            for table_name, create_sql in rows:
                table = Table(
                    name=table_name,
                    schema="",
                    comment=(create_sql or "").strip().split("\n")[0][:200] or None,
                )
                table.row_estimate = self._count(sqlite_conn, table_name)
                for info in sqlite_conn.execute(
                    f'PRAGMA table_info("{table_name}")'
                ).fetchall():
                    cid, name, data_type, notnull, default, pk = info
                    table.columns.append(
                        Column(
                            name=name,
                            data_type=data_type or "TEXT",
                            nullable=not bool(notnull),
                            default=default,
                            is_pk=bool(pk),
                        )
                    )
                for fk in sqlite_conn.execute(
                    f'PRAGMA foreign_key_list("{table_name}")'
                ).fetchall():
                    fk_table, fk_from, fk_to = fk[2], fk[3], fk[4]
                    for column in table.columns:
                        if column.name == fk_from:
                            column.is_fk = True
                            column.fk_ref = f"{fk_table}.{fk_to or 'id'}"
                tables.append(table)
            return tables
        finally:
            sqlite_conn.close()

    @contextmanager
    def _cursor(self, conn: dict[str, Any], database: str,
                sql: str) -> Iterator[Any]:
        """Yield a sqlite3 cursor with the statement executed.

        Args:
            conn: The connection mapping.
            database: Path to the database file.
            sql: The validated statement.

        Yields:
            The cursor.
        """
        sqlite_conn = self.connect(conn, database)
        try:
            yield sqlite_conn.execute(sql)
        finally:
            sqlite_conn.close()

    def explain(self, conn: dict[str, Any], database: str, sql: str) -> str:
        """Return the query plan as pipe-separated text."""
        sqlite_conn = self.connect(conn, database)
        try:
            rows = sqlite_conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
        finally:
            sqlite_conn.close()
        return "\n".join(" | ".join(str(v) for v in row) for row in rows)

    @staticmethod
    def _count(sqlite_conn, table_name: str) -> int | None:
        """Return the exact row count of a table, or None if it cannot be read."""
        try:
            return sqlite_conn.execute(
                f'SELECT COUNT(*) FROM "{table_name}"'
            ).fetchone()[0]
        except sqlite3.Error:
            return None

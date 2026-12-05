"""MySQL / MariaDB dialect."""

from __future__ import annotations

import time
from typing import Any

import pymysql

from .base import Column, Dialect, QueryResult, Table

SCHEMA_QUERY = """
SELECT
    TABLE_NAME,
    TABLE_COMMENT,
    TABLE_ROWS,
    COLUMN_NAME,
    COLUMN_TYPE,
    IS_NULLABLE,
    COLUMN_DEFAULT,
    COLUMN_COMMENT,
    COLUMN_KEY
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = %s
ORDER BY TABLE_NAME, ORDINAL_POSITION
"""

FK_QUERY = """
SELECT
    TABLE_NAME,
    COLUMN_NAME,
    REFERENCED_TABLE_NAME,
    REFERENCED_COLUMN_NAME
FROM information_schema.KEY_COLUMN_USAGE
WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL
"""


class MySQLDialect(Dialect):
    """Read-only access to MySQL and MariaDB."""

    kind = "mysql"
    label = "MySQL"

    def connect(self, conn: dict[str, Any], database: str | None = None):
        """Open a read-only connection with a 15 second execution timeout.

        Args:
            conn: The connection mapping.
            database: Database to connect to, defaulting to the connection's
                own database.

        Returns:
            A pymysql connection.
        """
        target = database or conn.get("database")
        mysql_conn = pymysql.connect(
            host=conn.get("host") or "localhost",
            port=int(conn.get("port") or 3306),
            user=conn.get("user") or "",
            password=conn.get("password") or "",
            database=target,
            connect_timeout=10,
            charset=conn.get("charset") or "utf8mb4",
            read_timeout=20,
            cursorclass=pymysql.cursors.Cursor,
        )
        with mysql_conn.cursor() as cursor:
            cursor.execute("SET SESSION TRANSACTION READ ONLY")
            cursor.execute("SET SESSION MAX_EXECUTION_TIME = 15000")
        return mysql_conn

    def list_databases(self, conn: dict[str, Any]) -> list[str]:
        """Return the databases, excluding the server's own system schemas."""
        mysql_conn = self.connect(conn, conn.get("database"))
        try:
            with mysql_conn.cursor() as cursor:
                cursor.execute("SHOW DATABASES")
                rows = cursor.fetchall()
            return [row[0] for row in rows
                    if row[0] not in ("information_schema", "performance_schema",
                                      "mysql", "sys")]
        finally:
            mysql_conn.close()

    def introspect(self, conn: dict[str, Any], database: str,
                   schema: str | None = None) -> list[Table]:
        """Read table structure from ``information_schema``.

        Args:
            conn: The connection mapping.
            database: The database to inspect.
            schema: Ignored; MySQL has no separate schema level.

        Returns:
            The tables with columns, keys and comments populated.
        """
        mysql_conn = self.connect(conn, database)
        try:
            with mysql_conn.cursor() as cursor:
                cursor.execute(SCHEMA_QUERY, (database,))
                rows = cursor.fetchall()
                cursor.execute(FK_QUERY, (database,))
                fk_rows = cursor.fetchall()
        finally:
            mysql_conn.close()

        fk_map = {
            (row[0], row[1]): (row[2], row[3]) for row in fk_rows
        }
        tables: dict[str, Table] = {}
        for row in rows:
            (table_name, table_comment, table_rows, column_name, column_type,
             is_nullable, column_default, column_comment, column_key) = row
            table = tables.get(table_name)
            if table is None:
                table = Table(
                    name=table_name,
                    schema=database,
                    comment=table_comment or None,
                    row_estimate=int(table_rows) if table_rows is not None else None,
                )
                tables[table_name] = table
            fk_ref = fk_map.get((table_name, column_name))
            table.columns.append(
                Column(
                    name=column_name,
                    data_type=column_type,
                    nullable=is_nullable == "YES",
                    default=column_default,
                    comment=column_comment or None,
                    is_pk=column_key == "PRI",
                    is_fk=fk_ref is not None,
                    fk_ref=(
                        f"{fk_ref[0]}.{fk_ref[1]}" if fk_ref else None
                    ),
                )
            )
        return list(tables.values())

    def run(self, conn: dict[str, Any], database: str, sql: str,
            max_rows: int = 500) -> QueryResult:
        """Execute a statement and return at most ``max_rows`` rows.

        Args:
            conn: The connection mapping.
            database: The database to run against.
            sql: The validated statement.
            max_rows: Row cap; one extra row is fetched to detect truncation.

        Returns:
            The result set, flagged ``truncated`` when rows were dropped.
        """
        started = time.perf_counter()
        mysql_conn = self.connect(conn, database)
        try:
            with mysql_conn.cursor() as cursor:
                cursor.execute(sql)
                columns = [desc[0] for desc in (cursor.description or [])]
                rows = cursor.fetchmany(max_rows + 1)
        finally:
            mysql_conn.close()
        elapsed = (time.perf_counter() - started) * 1000
        truncated = len(rows) > max_rows
        rows = rows[:max_rows]
        return QueryResult(
            columns=columns,
            rows=[list(row) for row in rows],
            elapsed_ms=elapsed,
            truncated=truncated,
            row_count=len(rows),
        )

    def explain(self, conn: dict[str, Any], database: str, sql: str) -> str:
        """Return the execution plan as a pipe-separated text table."""
        mysql_conn = self.connect(conn, database)
        try:
            with mysql_conn.cursor() as cursor:
                cursor.execute("EXPLAIN " + sql)
                rows = cursor.fetchall()
                columns = [desc[0] for desc in (cursor.description or [])]
        finally:
            mysql_conn.close()
        lines = [" | ".join(columns)]
        for row in rows:
            lines.append(" | ".join("" if v is None else str(v) for v in row))
        return "\n".join(lines)

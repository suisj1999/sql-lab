"""PostgreSQL dialect."""

from __future__ import annotations

import json
import time
from typing import Any

import psycopg

from .base import Column, Dialect, QueryResult, Table

SCHEMA_QUERY = """
SELECT
    n.nspname                                   AS schema_name,
    c.relname                                   AS table_name,
    obj_description(c.oid)                     AS table_comment,
    GREATEST(c.reltuples, 0)::bigint            AS row_estimate,
    a.attname                                   AS column_name,
    format_type(a.atttypid, a.atttypmod)        AS data_type,
    NOT a.attnotnull                            AS nullable,
    pg_get_expr(d.adbin, d.adrelid)             AS default_expr,
    col_description(c.oid, a.attnum)           AS column_comment,
    COALESCE(pk.is_pk, false)                   AS is_pk,
    fk.ref_table                                AS fk_table,
    fk.ref_column                               AS fk_column
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
LEFT JOIN LATERAL (
    SELECT true AS is_pk
    FROM pg_constraint pc
    WHERE pc.conrelid = c.oid AND pc.contype = 'p' AND a.attnum = ANY(pc.conkey)
    LIMIT 1
) pk ON true
LEFT JOIN LATERAL (
    SELECT fnc.relname AS ref_table,
           fa.attname   AS ref_column
    FROM pg_constraint pc
    JOIN pg_class fnc ON fnc.oid = pc.confrelid
    JOIN pg_attribute fa ON fa.attrelid = pc.confrelid AND fa.attnum = pc.confkey[1]
    WHERE pc.conrelid = c.oid AND pc.contype = 'f' AND a.attnum = ANY(pc.conkey)
    LIMIT 1
) fk ON true
WHERE c.relkind IN ('r', 'p', 'v', 'm')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
  AND (%s::text IS NULL OR n.nspname = %s::text)
ORDER BY n.nspname, c.relname, a.attnum
"""


class PostgresDialect(Dialect):
    """Read-only access to PostgreSQL."""

    kind = "postgres"
    label = "PostgreSQL"

    def connect(self, conn: dict[str, Any], database: str | None = None):
        """Open a read-only connection with a 15 second statement timeout.

        Args:
            conn: The connection mapping.
            database: Database to connect to, defaulting to the connection's
                own database and then to ``postgres``.

        Returns:
            A psycopg connection.
        """
        target = database or conn.get("database") or "postgres"
        psycopg_conn = psycopg.connect(
            host=conn.get("host") or "localhost",
            port=int(conn.get("port") or 5432),
            user=conn.get("user") or "",
            password=conn.get("password") or "",
            dbname=target,
            connect_timeout=10,
            options="-c default_transaction_read_only=on -c statement_timeout=15000",
        )
        psycopg_conn.execute("SET default_transaction_read_only = on")
        psycopg_conn.execute("SET statement_timeout = '15s'")
        return psycopg_conn

    def list_databases(self, conn: dict[str, Any]) -> list[str]:
        """Return the connectable, non-template databases."""
        with self.connect(conn, conn.get("database") or "postgres") as psycopg_conn:
            rows = psycopg_conn.execute(
                "SELECT datname FROM pg_database "
                "WHERE datistemplate = false AND datallowconn "
                "ORDER BY datname"
            ).fetchall()
            return [row[0] for row in rows]

    def list_schemas(self, conn: dict[str, Any], database: str) -> list[str]:
        """Return the non-system schemas of a database."""
        with self.connect(conn, database) as psycopg_conn:
            rows = psycopg_conn.execute(
                "SELECT nspname FROM pg_namespace "
                "WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') "
                "ORDER BY nspname"
            ).fetchall()
            return [row[0] for row in rows]

    def introspect(self, conn: dict[str, Any], database: str,
                   schema: str | None = None) -> list[Table]:
        """Read tables, views and materialised views with their columns.

        Args:
            conn: The connection mapping.
            database: The database to inspect.
            schema: Restrict to one schema, or None for all of them.

        Returns:
            The tables with columns, keys and comments populated.
        """
        with self.connect(conn, database) as psycopg_conn:
            rows = psycopg_conn.execute(SCHEMA_QUERY, (schema, schema)).fetchall()

        tables: dict[tuple[str, str], Table] = {}
        for row in rows:
            (schema_name, table_name, table_comment, row_estimate, column_name,
             data_type, nullable, default_expr, column_comment, is_pk,
             fk_table, fk_column) = row
            key = (schema_name, table_name)
            if key not in tables:
                tables[key] = Table(
                    name=table_name,
                    schema=schema_name,
                    comment=table_comment,
                    row_estimate=int(row_estimate) if row_estimate is not None else None,
                )
            tables[key].columns.append(
                Column(
                    name=column_name,
                    data_type=data_type,
                    nullable=bool(nullable),
                    default=default_expr,
                    comment=column_comment,
                    is_pk=bool(is_pk),
                    is_fk=fk_table is not None,
                    fk_ref=(
                        f"{fk_table}.{fk_column}" if fk_table and fk_column else fk_table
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
        with self.connect(conn, database) as psycopg_conn:
            with psycopg_conn.cursor() as cursor:
                cursor.execute(sql)
                columns = [desc.name for desc in (cursor.description or [])]
                rows = cursor.fetchmany(max_rows + 1)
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
        """Return the execution plan as pretty-printed JSON."""
        with self.connect(conn, database) as psycopg_conn:
            rows = psycopg_conn.execute(
                "EXPLAIN (FORMAT JSON, COSTS TRUE, VERBOSE FALSE) " + sql
            ).fetchall()
        payload = rows[0][0] if rows else []
        return json.dumps(payload, ensure_ascii=False, indent=2)

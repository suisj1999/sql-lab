"""Dialect abstraction.

Each dialect is responsible for four things:

  1. Opening a read-only connection.
  2. Listing the available databases and schemas.
  3. Reading table structure, for the UI and for LLM context.
  4. Running a read-only statement and returning the result set.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Any, Iterator


@dataclass
class Column:
    """A single column of a table."""

    name: str
    data_type: str
    nullable: bool = True
    default: str | None = None
    comment: str | None = None
    is_pk: bool = False
    is_fk: bool = False
    fk_ref: str | None = None


@dataclass
class Table:
    """A table or view, with its columns."""

    name: str
    schema: str = ""
    comment: str | None = None
    row_estimate: int | None = None
    columns: list[Column] = field(default_factory=list)

    @property
    def qualified(self) -> str:
        """The schema-qualified name, or the bare name when there is no schema."""
        return f"{self.schema}.{self.name}" if self.schema else self.name

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable mapping including :attr:`qualified`."""
        data = asdict(self)
        data["qualified"] = self.qualified
        return data


@dataclass
class QueryResult:
    """The outcome of running one statement."""

    columns: list[str]
    rows: list[list[Any]]
    elapsed_ms: float
    truncated: bool = False
    row_count: int = 0
    notice: str | None = None


def column_names(description: Any) -> list[str]:
    """Return the column names carried by a cursor description.

    Drivers disagree on the shape: psycopg hands out objects with a ``name``
    attribute, pymysql and sqlite3 hand out plain tuples.

    Args:
        description: The cursor's ``description`` attribute, or None.

    Returns:
        The column names in order.
    """
    names: list[str] = []
    for desc in description or []:
        name = getattr(desc, "name", None)
        if name is None:
            name = desc[0]
        names.append(name)
    return names


def build_query_result(description: Any, raw_rows: list[Any], max_rows: int,
                       elapsed_ms: float) -> QueryResult:
    """Turn a fetched row set into a result, applying the row cap.

    This is the third layer of the read-only boundary: one extra row is
    fetched to detect truncation and then dropped. It lives here so that no
    dialect can widen the cap on its own.

    Args:
        description: The cursor's ``description`` attribute.
        raw_rows: The rows fetched, at most ``max_rows + 1`` of them.
        max_rows: The row cap.
        elapsed_ms: How long the statement took.

    Returns:
        The result set, flagged ``truncated`` when rows were dropped.
    """
    truncated = len(raw_rows) > max_rows
    rows = raw_rows[:max_rows]
    return QueryResult(
        columns=column_names(description),
        rows=[list(row) for row in rows],
        elapsed_ms=elapsed_ms,
        truncated=truncated,
        row_count=len(rows),
    )


class Dialect:
    """Base class for dialects. Subclasses must implement every abstract method."""

    kind: str = ""
    label: str = ""

    def connect(self, conn: dict[str, Any], database: str | None = None):
        """Open a read-only connection.

        Args:
            conn: The connection mapping from the config.
            database: The database to connect to, defaulting to the
                connection's own database.

        Returns:
            A driver-level connection object.
        """
        raise NotImplementedError

    def list_databases(self, conn: dict[str, Any]) -> list[str]:
        """Return the databases reachable through this connection."""
        raise NotImplementedError

    def list_schemas(self, conn: dict[str, Any], database: str) -> list[str]:
        """Return the schemas in a database.

        Only PostgreSQL has a schema level; the other dialects return an
        empty list.

        Args:
            conn: The connection mapping.
            database: The database to inspect.

        Returns:
            Schema names, or an empty list.
        """
        return []

    def introspect(self, conn: dict[str, Any], database: str,
                   schema: str | None = None) -> list[Table]:
        """Read the structure of every table in a database.

        Args:
            conn: The connection mapping.
            database: The database to inspect.
            schema: Restrict to one schema, or None for all of them.

        Returns:
            The tables with their columns populated.
        """
        raise NotImplementedError

    def run(self, conn: dict[str, Any], database: str, sql: str,
            max_rows: int = 500) -> QueryResult:
        """Execute a validated read-only statement.

        The row cap and the truncation rule live here, not in the dialects, so
        that the third layer of the read-only boundary has exactly one
        implementation. Subclasses only supply the cursor.

        Args:
            conn: The connection mapping.
            database: The database to run against.
            sql: The statement, already through ``safety.check_readonly``.
            max_rows: Row cap; one extra row is fetched to detect truncation.

        Returns:
            The result set, flagged ``truncated`` when rows were dropped.
        """
        started = time.perf_counter()
        with self._cursor(conn, database, sql) as cursor:
            description = cursor.description
            raw_rows = cursor.fetchmany(max_rows + 1)
        elapsed = (time.perf_counter() - started) * 1000
        return build_query_result(description, raw_rows, max_rows, elapsed)

    @contextmanager
    def _cursor(self, conn: dict[str, Any], database: str,
                sql: str) -> Iterator[Any]:
        """Yield a cursor with the statement already executed.

        Args:
            conn: The connection mapping.
            database: The database to run against.
            sql: The validated statement.

        Yields:
            A cursor positioned on the first row of the result set.
        """
        raise NotImplementedError

    def explain(self, conn: dict[str, Any], database: str, sql: str) -> str:
        """Return the database's execution plan for a statement.

        Args:
            conn: The connection mapping.
            database: The database to run against.
            sql: The statement, already through ``safety.check_readonly``.

        Returns:
            The plan rendered as text.
        """
        raise NotImplementedError

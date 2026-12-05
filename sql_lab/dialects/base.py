"""Dialect abstraction.

Each dialect is responsible for four things:

  1. Opening a read-only connection.
  2. Listing the available databases and schemas.
  3. Reading table structure, for the UI and for LLM context.
  4. Running a read-only statement and returning the result set.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any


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

        Args:
            conn: The connection mapping.
            database: The database to run against.
            sql: The statement, already through ``safety.check_readonly``.
            max_rows: Row cap; results beyond it are dropped and flagged.

        Returns:
            The result set.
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

    # -- Shared helpers for subclasses --

    @staticmethod
    def _timed(fn, *args, **kwargs):
        """Call ``fn`` and return ``(result, elapsed_milliseconds)``."""
        started = time.perf_counter()
        result = fn(*args, **kwargs)
        return result, (time.perf_counter() - started) * 1000

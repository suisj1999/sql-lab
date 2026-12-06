"""The row cap and the truncation rule live in one place.

The third layer of the read-only boundary — fetch one row more than the cap,
drop it, flag the result — is implemented once in ``dialects.base``. These
tests pin that behaviour without opening a database.
"""

from __future__ import annotations

import unittest
from contextlib import contextmanager

from sql_lab.dialects.base import Dialect, build_query_result, column_names


class NamedDesc:
    """A psycopg-style description entry: an object with a ``name``."""

    def __init__(self, name):
        self.name = name


class TupleDesc(tuple):
    """A pymysql / sqlite3-style description entry: a plain tuple."""

    def __new__(cls, name):
        return super().__new__(cls, (name,))


class FakeDialect(Dialect):
    """A dialect whose cursor is faked, to exercise the template method."""

    kind = "fake"

    def __init__(self, description, rows):
        self.description = description
        self.rows = rows
        self.fetched = None

    def connect(self, conn, database=None):
        """No connection is needed."""
        raise AssertionError("not used")

    @contextmanager
    def _cursor(self, conn, database, sql):
        """Yield a fake cursor over the canned rows."""
        outer = self

        class FakeCursor:
            description = outer.description

            def fetchmany(self, size):
                outer.fetched = size
                return outer.rows

        yield FakeCursor()


class ColumnNames(unittest.TestCase):
    """Drivers describe their result set differently."""

    def test_psycopg_style_names_are_read_from_the_attribute(self):
        self.assertEqual(
            column_names([NamedDesc("id"), NamedDesc("name")]),
            ["id", "name"],
        )

    def test_tuple_style_names_are_read_from_the_first_item(self):
        self.assertEqual(
            column_names([TupleDesc("id"), TupleDesc("name")]),
            ["id", "name"],
        )

    def test_a_missing_description_gives_no_columns(self):
        self.assertEqual(column_names(None), [])
        self.assertEqual(column_names([]), [])


class BuildQueryResult(unittest.TestCase):
    """The row cap is applied when the result is built."""

    def result(self, row_count, max_rows=2):
        """Build a result holding ``row_count`` rows of one column."""
        rows = [(i,) for i in range(row_count)]
        return build_query_result([TupleDesc("n")], rows, max_rows, 1.5)

    def test_rows_below_the_cap_are_kept_whole(self):
        result = self.result(2)
        self.assertEqual(result.rows, [[0], [1]])
        self.assertFalse(result.truncated)
        self.assertEqual(result.row_count, 2)

    def test_rows_above_the_cap_are_dropped_and_flagged(self):
        result = self.result(3)
        self.assertEqual(result.rows, [[0], [1]])
        self.assertTrue(result.truncated)
        self.assertEqual(result.row_count, 2)

    def test_the_elapsed_time_is_carried_over(self):
        self.assertEqual(self.result(1).elapsed_ms, 1.5)


class RunTemplate(unittest.TestCase):
    """``Dialect.run`` owns the fetch size and the truncation decision."""

    def test_one_extra_row_is_fetched_to_detect_truncation(self):
        dialect = FakeDialect([TupleDesc("n")], [(0,), (1,), (2,)])
        result = dialect.run({}, "db", "SELECT 1", max_rows=2)
        self.assertEqual(dialect.fetched, 3)
        self.assertTrue(result.truncated)
        self.assertEqual(result.row_count, 2)

    def test_the_result_is_not_truncated_when_the_rows_fit(self):
        dialect = FakeDialect([NamedDesc("n")], [(0,), (1,)])
        result = dialect.run({}, "db", "SELECT 1", max_rows=2)
        self.assertFalse(result.truncated)
        self.assertEqual(result.columns, ["n"])
        self.assertEqual(result.rows, [[0], [1]])


if __name__ == "__main__":
    unittest.main()

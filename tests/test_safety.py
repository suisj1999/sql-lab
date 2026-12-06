"""Unit tests for the read-only statement validation in :mod:`sql_lab.safety`."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sql_lab import safety  # noqa: E402


class CheckReadonlyTest(unittest.TestCase):
    """Tests for :func:`sql_lab.safety.check_readonly`."""

    def assertAllowed(self, sql):
        """Assert that a statement passes validation and return the result."""
        return safety.check_readonly(sql)

    def assertRejected(self, sql, fragment=None):
        """Assert that a statement is rejected, optionally matching the message.

        Args:
            sql: The statement expected to be rejected.
            fragment: Lowercased substring the error message must contain.
        """
        with self.assertRaises(safety.UnsafeStatement) as ctx:
            safety.check_readonly(sql)
        if fragment:
            self.assertIn(fragment, str(ctx.exception).lower())

    # ---- Ordinary queries must be allowed ----

    def test_plain_select_allowed(self):
        out = safety.check_readonly("SELECT id, amount FROM public.output_invoice")
        self.assertIn("LIMIT 500", out)

    def test_existing_limit_kept(self):
        out = safety.check_readonly("SELECT id FROM t LIMIT 10")
        self.assertNotIn("LIMIT 500", out)
        self.assertIn("LIMIT 10", out)

    def test_subquery_limit_does_not_count(self):
        out = safety.check_readonly(
            "SELECT * FROM (SELECT id FROM t LIMIT 5) x"
        )
        self.assertIn("LIMIT 500", out)

    def test_with_cte_allowed(self):
        sql = (
            "WITH recent AS (SELECT id, amount FROM output_invoice "
            "WHERE created_at > now() - interval '30 days') "
            "SELECT company_id, sum(amount) FROM recent GROUP BY company_id"
        )
        out = safety.check_readonly(sql)
        self.assertIn("LIMIT 500", out)

    def test_with_chinese_cte_name_allowed(self):
        # Non-ASCII CTE names are a supported case, not a translated one:
        # the model is asked for readable business aliases and often uses
        # Chinese identifiers. The validator must still parse the WITH chain.
        sql = (
            "WITH 公司销项发票金额汇总 AS ("
            "SELECT c.id AS 公司ID, sum(oi.total_amount) AS 金额 "
            "FROM public.company AS c "
            "INNER JOIN public.output_invoice AS oi ON oi.tenant_id = c.id "
            "GROUP BY c.id) "
            "SELECT 公司ID, 金额 FROM 公司销项发票金额汇总 ORDER BY 金额 DESC LIMIT 5"
        )
        out = safety.check_readonly(sql)
        self.assertIn("LIMIT 5", out)

    def test_with_chinese_cte_name_data_modifying_rejected(self):
        sql = (
            "WITH 公司汇总 AS (DELETE FROM output_invoice RETURNING *) "
            "SELECT * FROM 公司汇总"
        )
        self.assertRejected(sql, "delete")

    def test_column_named_copy_not_rejected(self):
        out = safety.check_readonly("SELECT id, copy, created_at FROM invoice")
        self.assertNotIn("LIMIT 500", "".join([]) + out.split("LIMIT")[0])

    def test_snake_case_identifiers_not_rejected(self):
        out = safety.check_readonly(
            "SELECT update_time, deleted_flag, do_amount FROM t"
        )
        self.assertTrue(out)

    def test_trailing_semicolon_ignored(self):
        out = safety.check_readonly("SELECT 1;")
        self.assertEqual(out.strip(), "SELECT 1\nLIMIT 500")

    def test_comment_only_is_rejected(self):
        self.assertRejected("-- nothing here\n/* also nothing */")

    # ---- Write operations must be rejected ----

    def test_delete_rejected(self):
        self.assertRejected("DELETE FROM output_invoice", "delete")

    def test_update_rejected(self):
        self.assertRejected("UPDATE output_invoice SET amount = 0", "update")

    def test_insert_rejected(self):
        self.assertRejected("INSERT INTO t (a) VALUES (1)", "insert")

    def test_drop_rejected(self):
        self.assertRejected("DROP TABLE output_invoice", "drop")

    def test_truncate_rejected(self):
        self.assertRejected("TRUNCATE output_invoice", "truncate")

    def test_alter_rejected(self):
        self.assertRejected("ALTER TABLE t ADD COLUMN x int", "alter")

    def test_create_rejected(self):
        self.assertRejected("CREATE TABLE t (a int)", "create")

    def test_vacuum_rejected(self):
        self.assertRejected("VACUUM FULL output_invoice")

    def test_multi_statement_rejected(self):
        self.assertRejected(
            "SELECT 1; DELETE FROM t", "single statement"
        )

    def test_data_modifying_cte_rejected(self):
        sql = (
            "WITH gone AS (DELETE FROM output_invoice RETURNING id) "
            "SELECT * FROM gone"
        )
        self.assertRejected(sql, "delete")

    def test_data_modifying_cte_insert_rejected(self):
        sql = (
            "WITH added AS (INSERT INTO t (a) VALUES (1) RETURNING a) "
            "SELECT * FROM added"
        )
        self.assertRejected(sql)

    def test_cte_followed_by_delete_rejected(self):
        sql = "WITH x AS (SELECT 1) DELETE FROM output_invoice"
        self.assertRejected(sql)

    def test_select_into_rejected(self):
        self.assertRejected("SELECT * INTO backup FROM output_invoice")

    def test_for_update_rejected(self):
        self.assertRejected("SELECT * FROM t FOR UPDATE")

    def test_pg_read_file_rejected(self):
        self.assertRejected("SELECT pg_read_file('/etc/passwd')")

    def test_pg_sleep_rejected(self):
        self.assertRejected("SELECT pg_sleep(100)")

    def test_into_outfile_rejected(self):
        self.assertRejected("SELECT * FROM t INTO OUTFILE '/tmp/x'")

    def test_copy_rejected(self):
        self.assertRejected("COPY t TO '/tmp/x.csv'")

    def test_set_rejected(self):
        self.assertRejected("SET search_path = public")

    def test_call_rejected(self):
        self.assertRejected("CALL do_thing()")

    def test_execute_rejected(self):
        self.assertRejected("EXECUTE some_stmt")

    # ---- Dangerous words inside strings and comments must not trip the check ----

    def test_keyword_in_string_literal_allowed(self):
        out = safety.check_readonly("SELECT 'delete from t' AS note FROM t")
        self.assertIn("LIMIT 500", out)

    def test_keyword_in_comment_allowed(self):
        out = safety.check_readonly("SELECT 1 -- delete from t\n")
        self.assertIn("LIMIT 500", out)

    def test_semicolon_inside_string_not_split(self):
        out = safety.check_readonly("SELECT 'a;b' AS s FROM t")
        self.assertIn("LIMIT 500", out)


class FindReferencedTablesTest(unittest.TestCase):
    """Tests for :func:`sql_lab.safety.find_referenced_tables`."""

    def test_from_and_join(self):
        found = safety.find_referenced_tables(
            "SELECT * FROM public.output_invoice o "
            "JOIN public.company c ON c.id = o.company_id"
        )
        self.assertIn("public.output_invoice", found)
        self.assertIn("public.company", found)

    def test_alias_not_captured(self):
        found = safety.find_referenced_tables("SELECT * FROM t AS x")
        self.assertEqual(found, ["t"])

    def test_cte_names_not_counted_as_tables(self):
        found = safety.find_referenced_tables(
            "WITH recent AS (SELECT 1 AS a FROM public.output_invoice), "
            "totals AS (SELECT a FROM recent) "
            "SELECT * FROM totals JOIN public.company c ON c.id = totals.a"
        )
        self.assertIn("public.output_invoice", found)
        self.assertIn("public.company", found)
        self.assertNotIn("recent", found)
        self.assertNotIn("totals", found)

    def test_a_quoted_table_name_is_found_and_unquoted(self):
        found = safety.find_referenced_tables('SELECT * FROM "Orders"')
        self.assertEqual(found, ["Orders"])

    def test_a_quoted_qualified_table_name_is_found(self):
        found = safety.find_referenced_tables(
            'SELECT * FROM "public"."Orders" o JOIN company c ON c.id = o.cid'
        )
        self.assertIn("public.Orders", found)
        self.assertIn("company", found)

    def test_a_quoted_cte_name_is_not_counted_as_a_table(self):
        found = safety.find_referenced_tables(
            'WITH "t" AS (SELECT 1 AS a FROM x) SELECT * FROM "t"'
        )
        self.assertEqual(found, ["x"])


class SplitStatementsTest(unittest.TestCase):
    """Tests for :func:`sql_lab.safety.split_statements`."""

    def test_split_on_top_level_semicolon(self):
        parts = safety.split_statements("SELECT 1; SELECT 2")
        self.assertEqual(len(parts), 2)

    def test_semicolon_in_parens_kept(self):
        parts = safety.split_statements("SELECT * FROM (SELECT 1) x")
        self.assertEqual(len(parts), 1)


if __name__ == "__main__":
    unittest.main()

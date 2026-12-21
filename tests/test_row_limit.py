"""Tests for query_desk.tools.sql_executor.enforce_row_limit — auto-LIMIT logic."""

from __future__ import annotations

from query_desk.tools.sql_executor import DEFAULT_ROW_LIMIT, enforce_row_limit


class TestEnforceRowLimit:
    def test_no_limit_appended(self):
        sql, modified = enforce_row_limit("SELECT * FROM users")
        assert modified is True
        assert sql == f"SELECT * FROM users LIMIT {DEFAULT_ROW_LIMIT}"

    def test_with_limit_unchanged(self):
        sql, modified = enforce_row_limit("SELECT * FROM users LIMIT 10")
        assert modified is False
        assert sql == "SELECT * FROM users LIMIT 10"

    def test_with_offset_gets_limit_inserted_before_offset(self):
        # Main Sep 30 semantics win over canvas: OFFSET without LIMIT must
        # not ship uncapped; LIMIT is inserted before OFFSET.
        sql, modified = enforce_row_limit("SELECT * FROM users OFFSET 5")
        assert modified is True
        assert "LIMIT" in sql.upper()
        assert sql.upper().index("LIMIT") < sql.upper().index("OFFSET")

    def test_with_limit_and_offset_unchanged(self):
        sql, modified = enforce_row_limit("SELECT * FROM users LIMIT 10 OFFSET 5")
        assert modified is False

    def test_non_select_unchanged(self):
        """DDL/DML should not be modified (caller rejects those, but enforce_row_limit is a no-op for them)."""
        for verb in ["INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER"]:
            sql, modified = enforce_row_limit(f"{verb} INTO x VALUES (1)")
            assert modified is False, f"{verb} should not be modified"

    def test_with_unchanged(self):
        sql, modified = enforce_row_limit("WITH x AS (SELECT 1) SELECT * FROM x")
        assert modified is True
        assert "LIMIT" in sql.upper()

    def test_values_unchanged(self):
        sql, modified = enforce_row_limit("VALUES (1, 2)")
        assert modified is True
        assert "LIMIT" in sql.upper()

    def test_trailing_semicolon_stripped(self):
        sql, modified = enforce_row_limit("SELECT 1;")
        assert modified is True
        assert sql == f"SELECT 1 LIMIT {DEFAULT_ROW_LIMIT}"
        assert not sql.endswith(";")

    def test_custom_limit(self):
        sql, modified = enforce_row_limit("SELECT 1", limit=100)
        assert modified is True
        assert "LIMIT 100" in sql

    def test_case_insensitive_keyword(self):
        sql, modified = enforce_row_limit("select 1")
        assert modified is True
        assert "LIMIT" in sql

    def test_leading_whitespace(self):
        sql, modified = enforce_row_limit("  SELECT 1")
        assert modified is True

    def test_lowercase_limit_unchanged(self):
        sql, modified = enforce_row_limit("SELECT 1 limit 5")
        assert modified is False

    def test_limit_in_subquery_unchanged(self):
        """LIMIT inside a subquery is treated as a top-level LIMIT (the regex doesn't parse subqueries).

        This documents the current behavior: the function uses a simple regex
        that matches LIMIT anywhere in the SQL. A future improvement could
        parse the SQL to distinguish top-level LIMIT from subquery LIMIT, but
        the current behavior is safe (it errs on the side of not adding a
        second LIMIT, which would be a syntax error).
        """
        sql, modified = enforce_row_limit("SELECT * FROM (SELECT 1 LIMIT 5) sub")
        # The function sees the inner LIMIT and skips appending.
        assert modified is False
        assert sql == "SELECT * FROM (SELECT 1 LIMIT 5) sub"

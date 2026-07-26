"""Tests for query_desk.tools.safety — the read-only SQL guardrail.

This is security-critical code: it's the only thing between a malicious or
accidentally destructive query and the user's database. Every branch must be
tested.
"""

from __future__ import annotations

from query_desk.tools.safety import (
    READ_ONLY_VERBS,
    _split_statements,
    _strip_sql_comments,
    is_safe_identifier,
    validate_read_only,
)

# --- validate_read_only ---


class TestValidateReadOnly:
    def test_empty_sql_rejected(self):
        ok, err = validate_read_only("")
        assert ok is False
        assert "empty" in err.lower()

    def test_whitespace_only_rejected(self):
        ok, err = validate_read_only("   \n  \t  ")
        assert ok is False

    def test_select_accepted(self):
        assert validate_read_only("SELECT 1") == (True, "")

    def test_with_accepted(self):
        assert validate_read_only("WITH x AS (SELECT 1) SELECT * FROM x") == (True, "")

    def test_values_accepted(self):
        assert validate_read_only("VALUES (1, 2), (3, 4)") == (True, "")

    def test_show_accepted(self):
        assert validate_read_only("SHOW TABLES") == (True, "")

    def test_describe_accepted(self):
        assert validate_read_only("DESCRIBE users") == (True, "")

    def test_desc_accepted(self):
        assert validate_read_only("DESC users") == (True, "")

    def test_explain_accepted(self):
        assert validate_read_only("EXPLAIN SELECT 1") == (True, "")

    def test_pragma_accepted(self):
        assert validate_read_only("PRAGMA table_info(users)") == (True, "")

    def test_drop_rejected(self):
        ok, err = validate_read_only("DROP TABLE users")
        assert ok is False
        assert "read-only" in err.lower()
        assert "DROP" in err

    def test_insert_rejected(self):
        ok, err = validate_read_only("INSERT INTO users VALUES (1)")
        assert ok is False
        assert "INSERT" in err

    def test_update_rejected(self):
        ok, err = validate_read_only("UPDATE users SET name = 'x'")
        assert ok is False
        assert "UPDATE" in err

    def test_delete_rejected(self):
        ok, err = validate_read_only("DELETE FROM users")
        assert ok is False
        assert "DELETE" in err

    def test_create_rejected(self):
        ok, err = validate_read_only("CREATE TABLE x (a INT)")
        assert ok is False
        assert "CREATE" in err

    def test_alter_rejected(self):
        ok, err = validate_read_only("ALTER TABLE x ADD COLUMN y INT")
        assert ok is False
        assert "ALTER" in err

    def test_grant_rejected(self):
        ok, err = validate_read_only("GRANT ALL ON x TO public")
        assert ok is False
        assert "GRANT" in err

    def test_multi_statement_rejected(self):
        ok, err = validate_read_only("SELECT 1; DROP TABLE users")
        assert ok is False
        assert "multiple" in err.lower()

    def test_comment_prefixed_drop_rejected(self):
        """Comment-masked DDL must not slip through."""
        ok, err = validate_read_only("-- harmless\nDROP TABLE users")
        assert ok is False
        assert "DROP" in err

    def test_block_comment_prefixed_drop_rejected(self):
        ok, err = validate_read_only("/* comment */ DROP TABLE users")
        assert ok is False
        assert "DROP" in err

    def test_trailing_semicolon_stripped(self):
        assert validate_read_only("SELECT 1;") == (True, "")

    def test_leading_whitespace_accepted(self):
        assert validate_read_only("  SELECT 1") == (True, "")

    def test_case_insensitive_verb(self):
        assert validate_read_only("select 1") == (True, "")
        assert validate_read_only("SeLeCt 1") == (True, "")

    def test_quoted_semicolons_not_split(self):
        """Semicolons inside string literals must not be treated as statement separators."""
        assert validate_read_only("SELECT 'a;b'") == (True, "")

    def test_double_quoted_semicolons_not_split(self):
        assert validate_read_only('SELECT "a;b"') == (True, "")

    def test_all_readonly_verbs_covered(self):
        """Sanity: every verb in the allow-list is accepted."""
        for verb in READ_ONLY_VERBS:
            assert validate_read_only(f"{verb} 1")[0], f"{verb} should be allowed"


# --- _split_statements ---


class TestSplitStatements:
    def test_single_statement(self):
        assert _split_statements("SELECT 1") == ["SELECT 1"]

    def test_two_statements(self):
        assert _split_statements("SELECT 1; SELECT 2") == ["SELECT 1", "SELECT 2"]

    def test_trailing_semicolon_ignored(self):
        assert _split_statements("SELECT 1;") == ["SELECT 1"]

    def test_empty_string(self):
        assert _split_statements("") == []

    def test_quoted_semicolons_preserved(self):
        assert _split_statements("SELECT 'a;b'") == ["SELECT 'a;b'"]


# --- _strip_sql_comments ---


class TestStripComments:
    def test_line_comment_removed(self):
        result = _strip_sql_comments("-- comment\nSELECT 1")
        assert "comment" not in result
        assert "SELECT 1" in result

    def test_block_comment_removed(self):
        result = _strip_sql_comments("/* block */ SELECT 1")
        assert "block" not in result
        assert "SELECT 1" in result

    def test_multiline_block_comment_removed(self):
        result = _strip_sql_comments("/* line1\nline2 */ SELECT 1")
        assert "line1" not in result
        assert "line2" not in result

    def test_inline_comment_after_code_removed(self):
        result = _strip_sql_comments("SELECT 1 -- trailing")
        assert "trailing" not in result

    def test_no_comments(self):
        assert _strip_sql_comments("SELECT 1") == "SELECT 1"


# --- is_safe_identifier ---


class TestSafeIdentifier:
    def test_simple_name_accepted(self):
        assert is_safe_identifier("users") is True

    def test_underscore_accepted(self):
        assert is_safe_identifier("user_orders") is True

    def test_digits_accepted(self):
        assert is_safe_identifier("table_2024") is True

    def test_empty_rejected(self):
        assert is_safe_identifier("") is False

    def test_starts_with_digit_rejected(self):
        assert is_safe_identifier("2024_table") is False

    def test_with_quote_rejected(self):
        assert is_safe_identifier("users; DROP TABLE x") is False
        assert is_safe_identifier("users'") is False
        assert is_safe_identifier('users"') is False

    def test_with_spaces_rejected(self):
        assert is_safe_identifier("user orders") is False

    def test_with_dot_rejected(self):
        assert is_safe_identifier("schema.table") is False

    def test_with_dash_rejected(self):
        assert is_safe_identifier("user-orders") is False

    def test_sql_keyword_safe_identifier_false(self):
        """SQL keywords are syntactically valid as identifiers but we don't filter on that —
        the concern here is injection, not reserved words. A name like 'select' passes."""
        # This documents current behavior; if we want to filter keywords, that's a future change.
        assert is_safe_identifier("select") is True

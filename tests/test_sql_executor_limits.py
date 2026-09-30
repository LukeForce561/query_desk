"""Task ⑤: characterization tests for `enforce_row_limit` (pure) and the
auto-limit mechanics of `SQLExecutor.execute_to_df`.

Pins CURRENT behavior, including known quirks (see individual tests):
- OFFSET-only queries are left alone (explicit early return at
  sql_executor.py:26) — even though the query then has no LIMIT.
- The LIMIT/OFFSET regexes are naive: they match inside string literals
  and comments, so such queries are NOT given a LIMIT.
- `rstrip(";")` only strips a contiguous trailing run of semicolons, so
  `"SELECT 1 ; ;"` yields broken SQL (`"SELECT 1 ;  LIMIT 5000"`).
- `LIMIT` without a following space (`LIMIT5`) is not recognized → a
  second LIMIT is appended.
- Leading comments defeat the `^\\s*(SELECT|WITH|VALUES)` anchor.
- DDL/DML is returned untouched (docstring: caller must reject first).

The read-only guard is covered by test_sql_guard.py; this file only
touches LIMIT mechanics. Hermetic: in-memory SQLite, no network.
"""
from __future__ import annotations

import pandas as pd
import pytest

from query_desk.tools.sql_executor import DEFAULT_ROW_LIMIT, SQLExecutor, enforce_row_limit

N_ROWS = 10

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def executor() -> SQLExecutor:
    """SQLExecutor with a 10-row in-memory SQLite table (mirrors the
    fixture style of test_result_fidelity.py)."""
    ex = SQLExecutor()
    ex.register_engine("mem", ":memory:", "sqlite")
    df = pd.DataFrame({"n": range(N_ROWS)})
    df.to_sql("items", ex._engines["mem"], index=False, if_exists="replace")
    return ex


# ---------------------------------------------------------------------------
# enforce_row_limit — append matrix
# ---------------------------------------------------------------------------


def test_default_limit_constant():
    assert DEFAULT_ROW_LIMIT == 5000


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t",                       # plain SELECT
        "select * from t",                       # lowercase
        "WITH x AS (SELECT 1) SELECT * FROM x",  # CTE
        "VALUES (1)",                            # VALUES
        "  SELECT 1  ",                          # leading/trailing whitespace
        "SELECT 1;",                             # one trailing semicolon
        "SELECT 1;;",                            # multiple trailing semicolons
    ],
)
def test_appends_limit(sql):
    out, modified = enforce_row_limit(sql)
    assert modified is True
    # trailing semicolons are stripped before the clause is appended
    assert out.endswith(" LIMIT 5000")
    assert not out.rstrip().endswith(";")


@pytest.mark.parametrize(
    "sql",
    [
        "select * from t limit 5",                # lowercase limit
        "SELECT * FROM t LIMIT 5",                # uppercase limit
        "SELECT * FROM t   LIMIT  10",            # odd spacing
        "SELECT * FROM t LIMIT 2;",               # limit + semicolon
    ],
)
def test_existing_limit_left_unchanged(sql):
    """Already-limited queries come back byte-identical (original string,
    semicolon included — the cleaned copy is only used when appending)."""
    out, modified = enforce_row_limit(sql)
    assert (out, modified) == (sql, False)


def test_custom_limit_argument():
    out, modified = enforce_row_limit("SELECT 1", limit=10)
    assert (out, modified) == ("SELECT 1 LIMIT 10", True)


def test_returns_tuple_of_str_and_bool():
    out, modified = enforce_row_limit("SELECT 1")
    assert isinstance(out, str) and isinstance(modified, bool)


# ---------------------------------------------------------------------------
# enforce_row_limit — queries that are NOT modified (pinned quirks)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE t (a INT)",   # DDL — docstring says caller must
        "DROP TABLE t",             # reject these BEFORE calling; the
        "UPDATE t SET a = 1",       # function itself lets them through
        "DELETE FROM t",
        "INSERT INTO t VALUES (1)",
        "SELECT * FROM t OFFSET 10",            # OFFSET without LIMIT → untouched
        "-- c\nSELECT 1",                       # line comment beats the ^ anchor
        "/* hi */ SELECT 1",                    # block comment beats the ^ anchor
        "SELECT 1 -- LIMIT 99",                 # LIMIT inside trailing comment
        "SELECT * FROM t WHERE x = 'LIMIT 10'",  # LIMIT inside string literal
        "SELECT * FROM t WHERE x = 'OFFSET 5'",  # OFFSET inside string literal
    ],
)
def test_unchanged_returns_original(sql):
    out, modified = enforce_row_limit(sql)
    assert (out, modified) == (sql, False)


def test_quirk_offset_only_gets_no_limit():
    """`SELECT ... OFFSET 10` (no LIMIT) is returned unchanged — the
    OFFSET check at sql_executor.py:26 short-circuits, so the query ships
    without any row limit. Pinned as current behavior."""
    out, modified = enforce_row_limit("SELECT * FROM t ORDER BY id OFFSET 10")
    assert (out, modified) == ("SELECT * FROM t ORDER BY id OFFSET 10", False)


def test_quirk_string_literal_limit_suppresses_append():
    """The naive `\\bLIMIT\\s+\\d+` regex matches inside the literal, so
    the query is treated as already-limited and gets NO limit at all."""
    sql = "SELECT * FROM t WHERE note = 'LIMIT 10000'"
    out, modified = enforce_row_limit(sql)
    assert (out, modified) == (sql, False)


def test_quirk_limit_without_space_yields_double_limit():
    """`LIMIT5` (no whitespace) doesn't match `\\bLIMIT\\s+\\d+`, so a
    second LIMIT is appended → invalid SQL. Pinned, not fixed."""
    out, modified = enforce_row_limit("SELECT * FROM t LIMIT5")
    assert (out, modified) == ("SELECT * FROM t LIMIT5 LIMIT 5000", True)


def test_quirk_interleaved_semicolons_yield_broken_sql():
    """`rstrip(";")` only strips a *contiguous* trailing run; whitespace
    between semicolons leaves a mid-statement `;` before the appended
    LIMIT → `"SELECT 1 ;  LIMIT 5000"` is invalid SQL. Pinned, not fixed."""
    out, modified = enforce_row_limit("SELECT 1 ; ;")
    assert (out, modified) == ("SELECT 1 ;  LIMIT 5000", True)


def test_quirk_leading_comment_blocks_limit_entirely():
    """A comment before SELECT fails the start anchor, so no LIMIT is
    appended — commented queries silently ship unlimited."""
    out, modified = enforce_row_limit("-- analysis\nSELECT * FROM big_table")
    assert (out, modified) == ("-- analysis\nSELECT * FROM big_table", False)


# ---------------------------------------------------------------------------
# execute_to_df — auto-limit mechanics (guard interaction lives in
# test_sql_guard.py; here we only check the LIMIT plumbing)
# ---------------------------------------------------------------------------


def test_auto_limit_applies_executor_default(executor):
    """A 10-row table read through an executor with default_row_limit=3
    comes back with 3 rows: execute_to_df → enforce_row_limit(sql, 3)."""
    ex = SQLExecutor(default_row_limit=3)
    ex._engines["mem"] = executor._engines["mem"]
    df = ex.execute_to_df("mem", "SELECT * FROM items")
    assert len(df) == 3


def test_auto_limit_default_allows_small_results(executor):
    """With the default 5000 cap, a 10-row result is returned whole."""
    df = executor.execute_to_df("mem", "SELECT * FROM items")
    assert len(df) == N_ROWS
    assert list(df.columns) == ["n"]


def test_auto_limit_can_be_disabled(executor):
    """auto_limit=False skips enforce_row_limit entirely (no SQL rewrite)."""
    df = executor.execute_to_df("mem", "SELECT * FROM items", auto_limit=False)
    assert len(df) == N_ROWS


def test_explicit_limit_is_respected(executor):
    """An explicit LIMIT is left untouched by enforce_row_limit, so the
    executor's default never overrides the user's LIMIT."""
    df = executor.execute_to_df("mem", "SELECT * FROM items LIMIT 7")
    assert len(df) == 7


def test_missing_connection_raises(executor):
    with pytest.raises(ValueError, match="not found"):
        executor.execute_to_df("nope", "SELECT 1")

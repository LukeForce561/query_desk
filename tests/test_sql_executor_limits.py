"""Task ⑤ characterization tests for `enforce_row_limit` (pure) and the
auto-limit mechanics of `SQLExecutor.execute_to_df` — updated by Task ⑦
(fixes 2 and 7) and A-12's B-11 correction (comment-safe limiting).

Fixed behaviors (were pinned quirks; regression tests below):
- OFFSET-without-LIMIT now gets `LIMIT <n>` INSERTED BEFORE the OFFSET
  clause (bug #2: it used to ship the whole table uncapped; naive append
  would produce invalid `... OFFSET 10 LIMIT 5000`).
- String literals are masked before the LIMIT/OFFSET check (bug 7a: a
  literal containing "LIMIT 10" used to count as limited → uncapped).
- Leading `--`/`/* */` comments no longer defeat the statement-type
  anchor (bug 7b: commented SELECTs used to ship uncapped).
- Trailing `;`-runs + whitespace are fully normalized before appending
  (bug 7c: `"SELECT 1 ; ;"` used to yield invalid `"SELECT 1 ;  LIMIT 5000"`).
- Comment-safe limiting (B-11 fix 1): comments AND literals are masked
  (same length) before detection, so a keyword the engine will never
  execute can neither suppress the cap (`SELECT * FROM t -- LIMIT 99`
  was a comment-based cap bypass) nor fire the OFFSET insertion
  (`... -- OFFSET 10` misplaced LIMIT into the comment — both ran
  UNCAPPED while reporting modified=True). The append never lands
  inside a trailing comment: it goes on a new line (`... -- tail\\n
  LIMIT 5000`); a real `;` hidden behind a trailing comment is dropped.
  Execution-level tests below prove the outputs run capped on in-memory
  sqlite AND duckdb (string pins alone can bless a fake cap).

FLIPPED pin: `SELECT 1 -- LIMIT 99` used to be pinned "unchanged" as
correct behavior (comments deliberately visible → counted as limited).
That was the bypass itself: the comment's LIMIT is not a real clause, so
the honest output appends a real cap — `SELECT 1 -- LIMIT 99\\nLIMIT
5000` — which EXECUTES capped (see the comment-safety tests).

Remaining pinned quirk (still real, untouched):
- `LIMIT` without a following space (`LIMIT5`) is not recognized → a
  second LIMIT is appended.

Accepted masker residuals (docstring of `_mask_spans`): `$$...$$`
dollar-quotes, MySQL `#` comments and backslash escapes are not masked
(pre-existing, dialect-specific, no app path generates them).

The read-only guard is covered by test_sql_guard.py; this file only
touches LIMIT mechanics. Hermetic: in-memory SQLite/DuckDB, no network.
"""
from __future__ import annotations

import sqlite3

import duckdb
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
# enforce_row_limit — queries that are NOT modified (statement-type guard)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE t (a INT)",   # DDL — docstring says caller must
        "DROP TABLE t",             # reject these BEFORE calling; the
        "UPDATE t SET a = 1",       # function itself lets them through
        "DELETE FROM t",
        "INSERT INTO t VALUES (1)",
        # NOTE: `SELECT 1 -- LIMIT 99` MOVED OUT of this list — a LIMIT
        # keyword inside a comment is not a real clause, so the query is
        # unlimited and now gets a real cap (A-12/B-11 fix 1; see
        # test_comment_limit_does_not_suppress_append below).
    ],
)
def test_unchanged_returns_original(sql):
    out, modified = enforce_row_limit(sql)
    assert (out, modified) == (sql, False)


def test_limit_with_offset_left_unchanged():
    """LIMIT already present (before OFFSET, the valid order) → untouched."""
    sql = "SELECT * FROM t LIMIT 5 OFFSET 10"
    assert enforce_row_limit(sql) == (sql, False)


def test_offset_without_limit_gets_limit_inserted_before_offset():
    """Task ⑦ fix 2 (previously `test_quirk_offset_only_gets_no_limit`,
    which encoded bug #2): `SELECT ... OFFSET 10` used to ship uncapped.
    Now `LIMIT <n>` is inserted BEFORE the OFFSET clause — the only SQL
    order PostgreSQL/DuckDB/SQLite accept (naive append would produce
    invalid `... OFFSET 10 LIMIT 5000`)."""
    assert enforce_row_limit("SELECT * FROM t ORDER BY id OFFSET 10") == (
        "SELECT * FROM t ORDER BY id LIMIT 5000 OFFSET 10",
        True,
    )
    assert enforce_row_limit("SELECT * FROM t OFFSET 10") == (
        "SELECT * FROM t LIMIT 5000 OFFSET 10",
        True,
    )
    # lowercase offset keyword preserved as-is; only the LIMIT clause is inserted
    out, modified = enforce_row_limit("select * from t offset 10")
    assert (out, modified) == ("select * from t LIMIT 5000 offset 10", True)


def test_string_literal_limit_does_not_suppress_append():
    """Task ⑦ fix 7a (previously `test_quirk_string_literal_limit_
    suppresses_append`, which encoded bug #7a): literals are masked
    before the LIMIT/OFFSET check, so a literal containing "LIMIT 10000"
    no longer counts as an already-limited query."""
    out, modified = enforce_row_limit("SELECT * FROM t WHERE note = 'LIMIT 10000'")
    assert (out, modified) == ("SELECT * FROM t WHERE note = 'LIMIT 10000' LIMIT 5000", True)


def test_string_literal_offset_does_not_suppress_append():
    """Task ⑦ fix 7a: 'OFFSET 5' inside a literal is masked too — the
    query is genuinely unlimited, so the LIMIT is appended at the end
    (NOT inserted into the literal)."""
    out, modified = enforce_row_limit("SELECT * FROM t WHERE x = 'OFFSET 5'")
    assert (out, modified) == ("SELECT * FROM t WHERE x = 'OFFSET 5' LIMIT 5000", True)


def test_quirk_limit_without_space_yields_double_limit():
    """`LIMIT5` (no whitespace) doesn't match `\\bLIMIT\\s+\\d+`, so a
    second LIMIT is appended → invalid SQL. Pinned, not fixed."""
    out, modified = enforce_row_limit("SELECT * FROM t LIMIT5")
    assert (out, modified) == ("SELECT * FROM t LIMIT5 LIMIT 5000", True)


def test_interleaved_semicolons_normalized_before_append():
    """Task ⑦ fix 7c (previously `test_quirk_interleaved_semicolons_
    yield_broken_sql`, which encoded bug #7c): trailing `;`/whitespace
    runs are fully stripped before appending, so no mid-statement `;`
    survives ahead of the LIMIT. Result: valid `SELECT 1 LIMIT 5000`
    (old pin: invalid `"SELECT 1 ;  LIMIT 5000"`)."""
    out, modified = enforce_row_limit("SELECT 1 ; ;")
    assert (out, modified) == ("SELECT 1 LIMIT 5000", True)


def test_leading_comments_do_not_block_limit():
    """Task ⑦ fix 7b (previously `test_quirk_leading_comment_blocks_
    limit_entirely`, which encoded bug #7b): leading `--` and `/* */`
    comments are skipped before the statement-type anchor, so commented
    SELECTs get their LIMIT (old pins: returned unchanged → uncapped)."""
    out, modified = enforce_row_limit("-- analysis\nSELECT * FROM big_table")
    assert (out, modified) == ("-- analysis\nSELECT * FROM big_table LIMIT 5000", True)
    out, modified = enforce_row_limit("/* hi */ SELECT 1")
    assert (out, modified) == ("/* hi */ SELECT 1 LIMIT 5000", True)
    # …while a leading comment on DDL/DML still yields unchanged (anchor
    # sees the first real token: CREATE/DELETE are not SELECT-ish)
    out, modified = enforce_row_limit("-- drop\nDROP TABLE t")
    assert (out, modified) == ("-- drop\nDROP TABLE t", False)


# ---------------------------------------------------------------------------
# enforce_row_limit — comment safety (B-11 fix 1; string level)
# ---------------------------------------------------------------------------


def test_trailing_line_comment_appends_on_new_line():
    """Appending with a space would land INSIDE the trailing `--` comment
    (the LIMIT would be commented out — a fake cap). The clause goes on a
    fresh line instead, which escapes the line comment."""
    out, modified = enforce_row_limit("SELECT id FROM t -- tail")
    assert (out, modified) == ("SELECT id FROM t -- tail\nLIMIT 5000", True)
    out, modified = enforce_row_limit("SELECT id FROM t -- tail\n")
    assert (out, modified) == ("SELECT id FROM t -- tail\nLIMIT 5000", True)


def test_comment_limit_does_not_suppress_append():
    """FLIPPED pin (was in `test_unchanged_returns_original`): a LIMIT
    keyword inside a line comment is not a clause the engine executes, so
    it must NOT count as limited — otherwise `SELECT * FROM t -- LIMIT 1`
    ships the whole table uncapped (comment-based cap bypass). The honest
    output carries a REAL LIMIT outside the comment."""
    out, modified = enforce_row_limit("SELECT 1 -- LIMIT 99")
    assert (out, modified) == ("SELECT 1 -- LIMIT 99\nLIMIT 5000", True)
    out, modified = enforce_row_limit("SELECT * FROM t -- LIMIT 1")
    assert (out, modified) == ("SELECT * FROM t -- LIMIT 1\nLIMIT 5000", True)


def test_comment_offset_does_not_trigger_insertion():
    """`-- OFFSET 10` is not a real OFFSET clause: no insertion fires, no
    LIMIT lands inside the comment — plain newline-append path instead
    (contrast test_offset_without_limit_gets_limit_inserted_before_offset)."""
    out, modified = enforce_row_limit("SELECT * FROM t -- OFFSET 10")
    assert (out, modified) == ("SELECT * FROM t -- OFFSET 10\nLIMIT 5000", True)


def test_trailing_block_comment_appends_outside_it():
    """A closed `/* ... */` at the end does not swallow the append (it
    ends before EOF): plain space-append after `*/` is valid SQL."""
    out, modified = enforce_row_limit("SELECT * FROM t /* a\nb */")
    assert (out, modified) == ("SELECT * FROM t /* a\nb */ LIMIT 5000", True)
    out, modified = enforce_row_limit("SELECT * FROM t /* single */")
    assert (out, modified) == ("SELECT * FROM t /* single */ LIMIT 5000", True)


def test_unterminated_block_comment_appends_on_new_line():
    """Input is already invalid SQL (the read-only guard rejects
    unterminated comments upstream); we cannot reject it, so we degrade
    to the safest append: never inside the comment, always on a new
    line."""
    out, modified = enforce_row_limit("SELECT 1 /* unclosed")
    assert (out, modified) == ("SELECT 1 /* unclosed\nLIMIT 5000", True)


def test_semicolon_hidden_behind_trailing_comment_is_dropped():
    """`SELECT * FROM t; -- note` — raw rstrip stops at the comment text,
    so the real `;` survives it; appending then either falls inside the
    comment (old: silent uncapped run) or opens a second statement. The
    mask-aware tail walk drops the real `;` (the comment's own `;` is
    blanked, so it is never touched)."""
    out, modified = enforce_row_limit("SELECT * FROM t; -- note")
    assert (out, modified) == ("SELECT * FROM t -- note\nLIMIT 5000", True)
    # a ';' INSIDE the trailing comment is comment text, not a separator:
    out, modified = enforce_row_limit("SELECT 1 -- done;")
    assert (out, modified) == ("SELECT 1 -- done\nLIMIT 5000", True)


# ---------------------------------------------------------------------------
# enforce_row_limit — the GENERATED SQL must actually execute
# (in-memory SQLite; string-asserts alone can bless invalid SQL)
# ---------------------------------------------------------------------------


def _exec_limited(sql: str, engine) -> pd.DataFrame:
    """Run enforce_row_limit's OUTPUT (not the input) on the fixture DB."""
    out, modified = enforce_row_limit(sql)
    assert modified is True, f"expected modification for: {sql}"
    return pd.read_sql(out, engine)


def test_offset_output_runs_with_valid_limit_offset_order(executor):
    """The pre-inserted `LIMIT 5000 OFFSET 3` must be executable — the
    old naive append position (`OFFSET 3 LIMIT 5000`) is invalid SQL."""
    df = _exec_limited("SELECT * FROM items ORDER BY n OFFSET 3", executor._engines["mem"])
    assert list(df["n"]) == list(range(3, N_ROWS))  # skipped 3, kept the rest


def test_literal_limit_output_runs(executor):
    """Literal containing 'LIMIT 10' no longer suppresses the cap; the
    appended SQL executes (returns the non-matching, still-valid result)."""
    df = _exec_limited(
        "SELECT * FROM items WHERE CAST(n AS TEXT) = 'LIMIT 10'",
        executor._engines["mem"],
    )
    assert len(df) == 0  # valid SQL, no row matches the literal


def test_leading_comment_output_runs(executor):
    df = _exec_limited("-- analysis\nSELECT * FROM items", executor._engines["mem"])
    assert list(df["n"]) == list(range(N_ROWS))


def test_interleaved_semicolons_output_runs(executor):
    """Old output `"SELECT ... ;  LIMIT 5000"` was a syntax error; the
    normalized output must execute."""
    df = _exec_limited("SELECT * FROM items ; ;", executor._engines["mem"])
    assert list(df["n"]) == list(range(N_ROWS))


# ---------------------------------------------------------------------------
# B-11 acceptance: comment-safety inputs must EXECUTE capped — string
# matches alone can bless a cap that lands inside a comment (A-11's defect
# ran all three `--` cases uncapped: 50/50 rows). Both engines required:
# sqlite (mandatory) + duckdb (both are supported app backends; their
# comment semantics verified here — `--x` is a comment, duckdb nests
# block comments, sqlite does not).
# ---------------------------------------------------------------------------

BATTERY_ROWS = 50
BATTERY_LIMIT = 7

# (input_sql, expected_rows, expect_modified) — every row expectation is
# discriminating: a fake/absent cap returns all 50 rows, a real cap
# returns BATTERY_LIMIT; the already-limited query must come back
# unmodified (its own LIMIT governs).
COMMENT_SAFETY_INPUTS = [
    ("SELECT id FROM items -- tail", BATTERY_LIMIT, True),                       # trailing line comment
    ("SELECT id FROM items -- OFFSET 10", BATTERY_LIMIT, True),                  # comment OFFSET ≠ real OFFSET
    ("SELECT id FROM items -- LIMIT 99", BATTERY_LIMIT, True),                   # comment LIMIT ≠ real limit (bypass)
    ("SELECT id FROM items /* trailing\nblock comment */", BATTERY_LIMIT, True), # multi-line comment at END
    ("-- lead\nSELECT id FROM items", BATTERY_LIMIT, True),                      # leading comment anchor
    ("SELECT id FROM items WHERE 'LIMIT 10' = 'LIMIT 10'", BATTERY_LIMIT, True), # literal LIMIT still ignored
    ("SELECT id FROM items ORDER BY id OFFSET 10", BATTERY_LIMIT, True),         # real OFFSET → insert-before path
    ("SELECT id FROM items ORDER BY id LIMIT 5 OFFSET 10", 5, False),            # real LIMIT+OFFSET → unchanged
    ("SELECT id FROM items; -- note", BATTERY_LIMIT, True),                      # ';' hidden behind comment
]


@pytest.fixture(params=["sqlite", "duckdb"])
def battery_engine(request):
    """Fresh in-memory engine (sqlite3 or duckdb module) with a
    BATTERY_ROWS-row `items` table."""
    if request.param == "sqlite":
        con = sqlite3.connect(":memory:")
    else:
        con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE items (id BIGINT)")
    con.executemany("INSERT INTO items VALUES (?)", [(i,) for i in range(BATTERY_ROWS)])
    if request.param == "sqlite":
        con.commit()
    return request.param, con


@pytest.mark.parametrize("input_sql,expected_rows,expect_modified", COMMENT_SAFETY_INPUTS)
def test_comment_safety_output_executes_capped(
    battery_engine, input_sql, expected_rows, expect_modified
):
    """Run enforce_row_limit's OUTPUT on both engines and assert the row
    count proves a real cap (50-row table, limit=7 → 7 rows; the
    unchanged `LIMIT 5 OFFSET 10` case → its own 5 rows)."""
    engine_name, con = battery_engine
    out, modified = enforce_row_limit(input_sql, limit=BATTERY_LIMIT)
    assert modified is expect_modified, f"wrong modified flag for: {input_sql}"
    rows = con.execute(out).fetchall()
    assert len(rows) == expected_rows, (
        f"{engine_name}: {input_sql!r} -> {out!r} returned {len(rows)} rows, "
        f"expected {expected_rows}"
    )


def test_default_row_limit_caps_commented_query_end_to_end():
    """Headline B-11 proof through the real app path
    (execute_to_df → guard → enforce_row_limit → pandas): a 5001-row
    table read with a trailing line comment comes back with exactly
    DEFAULT_ROW_LIMIT rows. A-11's code appends the LIMIT INTO the
    comment → 5001 rows (uncapped)."""
    ex = SQLExecutor()  # default_row_limit = 5000
    ex.register_engine("mem5k", ":memory:", "sqlite")
    pd.DataFrame({"id": range(5001)}).to_sql(
        "big", ex._engines["mem5k"], index=False, if_exists="replace"
    )
    df = ex.execute_to_df("mem5k", "SELECT * FROM big -- tail comment")
    assert len(df) == DEFAULT_ROW_LIMIT
    # and a comment-embedded LIMIT cannot suppress it either:
    df = ex.execute_to_df("mem5k", "SELECT * FROM big -- LIMIT 1")
    assert len(df) == DEFAULT_ROW_LIMIT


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

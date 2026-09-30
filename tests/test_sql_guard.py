"""Read-only SQL guard: layered validation (single statement, masked
keyword scan, leading-token allowlist) plus executor defense in depth.

Hermetic: in-memory SQLite only — no network, no external DB. Mirrors the
fixture style of test_result_fidelity.py.
"""
from __future__ import annotations

import pandas as pd
import pytest

from query_desk.tools.agent_router import AgentRouter
from query_desk.tools.sql_executor import SQLExecutor
from query_desk.tools.sql_guard import validate_read_only

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def blocked(sql: str, contains: str | None = None) -> str:
    """Assert sql is rejected; return the reason (always 'Blocked: ...')."""
    ok, reason = validate_read_only(sql)
    assert not ok, f"should be blocked: {sql!r}"
    assert reason.startswith("Blocked:"), reason
    if contains is not None:
        assert contains in reason, f"{contains!r} not in {reason!r}"
    return reason


def allowed(sql: str) -> None:
    ok, reason = validate_read_only(sql)
    assert ok, f"should pass: {sql!r} -> {reason}"


# ---------------------------------------------------------------------------
# 1. Known bypasses must be blocked
# ---------------------------------------------------------------------------


def test_bypass_cte_dml_blocked():
    """WITH is first token but the CTE executes DELETE (PostgreSQL)."""
    blocked(
        "WITH t AS (DELETE FROM users RETURNING *) SELECT * FROM t",
        contains="DELETE",
    )


def test_bypass_cte_insert_blocked():
    blocked(
        "WITH d AS (INSERT INTO t VALUES (1)) SELECT * FROM d",
        contains="INSERT",
    )


def test_bypass_explain_analyze_blocked():
    """ANALYZE runs the plan on PostgreSQL AND DuckDB."""
    blocked("EXPLAIN ANALYZE DELETE FROM users", contains="EXPLAIN ANALYZE")
    blocked("EXPLAIN ANALYZE SELECT 1", contains="EXPLAIN ANALYZE")
    blocked("EXPLAIN (ANALYZE, BUFFERS) SELECT 1", contains="EXPLAIN ANALYZE")


def test_bypass_multi_statement_blocked():
    """psycopg2's simple-query protocol runs every statement in the string."""
    blocked("SELECT 1; DROP TABLE users", contains="multiple statements")
    blocked("SELECT 'safe'; UPDATE t SET a = 1", contains="multiple statements")
    blocked("SELECT 1;\nDELETE FROM users", contains="multiple statements")


def test_bypass_pragma_blocked():
    """PRAGMA was previously allowlisted; pragmas mutate state."""
    blocked("PRAGMA table_info(users)", contains="PRAGMA")
    blocked("pragma database_list", contains="PRAGMA")
    blocked("EXPLAIN PRAGMA table_info(users)", contains="PRAGMA")


@pytest.mark.parametrize(
    "sql,kw",
    [
        ("INSERT INTO t VALUES (1)", "INSERT"),
        ("UPDATE t SET a = 1", "UPDATE"),
        ("DELETE FROM t", "DELETE"),
        ("DROP TABLE t", "DROP"),
        ("ALTER TABLE t ADD c INT", "ALTER"),
        ("TRUNCATE TABLE t", "TRUNCATE"),
        ("CREATE TABLE t2 (a INT)", "CREATE"),
        ("COPY t FROM '/tmp/x.csv'", "COPY"),
        ("ATTACH 'other.db' AS other", "ATTACH"),
        ("LOAD my_extension", "LOAD"),
        ("INSTALL httpfs", "INSTALL"),
        ("CALL my_proc()", "CALL"),
        ("EXECUTE stmt1", "EXECUTE"),
        ("GRANT SELECT ON t TO bob", "GRANT"),
        ("REVOKE SELECT ON t FROM bob", "REVOKE"),
        ("VACUUM", "VACUUM"),
        ("MERGE INTO t USING s ON t.id = s.id", "MERGE"),
        ("SET search_path = pg_catalog", "SET"),
    ],
)
def test_bypass_first_token_writes_blocked(sql, kw):
    blocked(sql, contains=kw)


def test_bypass_hidden_write_mid_query_blocked():
    """Write keywords buried inside an otherwise allowed statement."""
    blocked("SELECT 1 FROM (DELETE FROM x) sub", contains="DELETE")
    blocked("SELECT * FROM t WHERE a IN (SELECT id FROM (UPDATE t SET a=1 RETURNING id) u)",
           contains="UPDATE")
    blocked("WITH m AS (MERGE INTO t USING s ON t.id=s.id WHEN MATCHED THEN DELETE) SELECT 1",
           contains="MERGE")


def test_bypass_select_into_blocked():
    """PostgreSQL SELECT INTO creates a table — INTO is scanned anywhere."""
    blocked("SELECT * INTO newt FROM t", contains="INTO")


def test_bypass_comment_before_write_still_blocked_but_comment_prefix_select_allowed():
    """Fixes the old fail-closed quirk: comments are stripped first, so a
    write behind a comment is caught by the keyword scan (not by accident)."""
    blocked("/* comment */ DROP TABLE x", contains="DROP")
    blocked("-- just a comment\nDELETE FROM t", contains="DELETE")
    allowed("/* q */ SELECT 1")  # the quirk: this used to be blocked


def test_bypass_stray_and_junk_semicolons_blocked():
    blocked("SELECT 1;;", contains="stray semicolon")
    blocked(";SELECT 1", contains="stray semicolon")
    blocked(";", contains="empty statement")


def test_bypass_unterminated_literal_or_comment_blocked():
    """Fail-closed: masking must never swallow the SQL after a broken literal."""
    blocked("SELECT 'oops", contains="unterminated string literal")
    blocked("SELECT \"oops", contains="unterminated string literal")
    blocked("SELECT $$oops", contains="unterminated")
    blocked("SELECT /* open", contains="unterminated")


def test_bypass_executable_comment_content_is_scanned():
    """MySQL /*! ... */ executes its content, so it must NOT be masked away."""
    blocked("SELECT 1 /*!50000 ; DROP TABLE t */", contains="multiple statements")
    # content with a write keyword visible to the scanner:
    blocked("UPDATE t /*!50000 */ SET a = 1", contains="UPDATE")


def test_bypass_empty_query_blocked():
    blocked("", contains="empty query")
    blocked("   \n  ", contains="empty query")
    blocked("-- only a comment", contains="empty query")


# ---------------------------------------------------------------------------
# 1b. Backslash-swallowed-terminator smuggle (B-4 critical bypass, A-5 fix)
# ---------------------------------------------------------------------------

# The masker used to honor MySQL `\'` escapes unconditionally, so `'a\'`
# swallowed the REAL closing quote and blinded layer 1: these payloads were
# validated (True, "") and sent to the DB, where DuckDB executes BOTH
# statements. Backslash is a literal inside quotes on PG/SQLite/DuckDB.
BACKSLASH_SMUGGLE = [
    "SELECT 'a\\' AS x; DROP TABLE users; -- '",
    'SELECT "a\\" ; DROP TABLE users; -- "',
    "SELECT 'a\\'; DELETE FROM users",  # third variant: no comment tail
]


@pytest.mark.parametrize("sql", BACKSLASH_SMUGGLE)
def test_bypass_backslash_smuggled_multi_statement_blocked(sql):
    """The `; DROP/DELETE` sits outside the real string literal once
    backslash stops being an escape → layer 1 must see multiple statements."""
    blocked(sql, contains="multiple statements")


def test_backslash_smuggle_reason_reports_statement_count():
    """Distinct L1 reason (not the unterminated-literal fallback)."""
    ok, reason = validate_read_only("SELECT 'a\\' AS x; DROP TABLE users; -- '")
    assert (ok, reason) == (
        False,
        "Blocked: multiple statements are not allowed (found 2).",
    )


def test_backslash_not_an_escape_fail_closed_and_paths_pass():
    """Rule: backslash is literal inside quotes (PG/SQLite/DuckDB semantics).
    MySQL-style `'don\'t'` then leaves an odd quote → fail-closed reject."""
    blocked("SELECT 'don\\'t' AS s", contains="unterminated string literal")
    blocked("SELECT 'it\\'s fine'; DROP TABLE t", contains="unterminated")
    # legit reads with backslashes in literals still pass:
    allowed("SELECT 'C:\\path\\to\\file' AS p")
    allowed("SELECT * FROM t WHERE p = 'C:\\dir\\'")
    allowed("SELECT 'a\\\\b' AS esc")  # double backslash: still one literal


# ---------------------------------------------------------------------------
# 2. Legit reads must still pass
# ---------------------------------------------------------------------------

LEGIT_READS = [
    "SELECT 1",
    "SELECT * FROM items",
    "SELECT * FROM items;",  # trailing semicolon
    "SELECT count(*) FROM items WHERE n < 10",
    # identifier containing a keyword stem must NOT trip \b scans:
    "SELECT delete_flag, created_at, update_d, load_time FROM orders WHERE email = 'a@b.c'",
    "SELECT update_flag FROM t",
    "WITH recent AS (SELECT * FROM orders WHERE n > 0) SELECT count(*) FROM recent",
    "EXPLAIN SELECT 1",
    "EXPLAIN (FORMAT JSON) SELECT 1",
    "/* q */ SELECT 1",  # leading comment (old guard blocked this)
    "-- leading comment\nSELECT 1",
    "/* a /* nested */ b */ SELECT 1",  # PostgreSQL nested comments
    "SELECT 'DROP TABLE x; delete' AS note",  # string literal with ; and keyword
    "SELECT * FROM t WHERE msg = 'please delete me'",  # literal word 'delete'
    "SELECT 'safe; drop table' || name FROM t",  # literal hiding a semicolon
    "SELECT replace(name, 'a', 'b') FROM t",  # REPLACE() is a READ function
    "SELECT 1 -- trailing comment mentioning delete\nFROM t",
    "VALUES (1), (2)",
    "SHOW TABLES",
    "DESCRIBE items",
    "DESC items",
    "SELECT $$ weird; delete $$ AS s",  # dollar-quoted literal (PostgreSQL)
    "SELECT * FROM t OFFSET 5",
    "SELECT * FROM t ORDER BY n DESC LIMIT 10",
    # Backslash is a LITERAL in PG/SQLite/DuckDB quotes (A-5 fix): paths pass.
    "SELECT 'C:\\path\\to\\file' AS p",
    "SELECT * FROM t WHERE p = 'C:\\dir\\'",  # trailing backslash before quote
    'SELECT "delete" FROM t',  # quoted reserved-word column (masked -> invisible to L2)
]


@pytest.mark.parametrize("sql", LEGIT_READS)
def test_legit_reads_pass(sql):
    allowed(sql)


# ---------------------------------------------------------------------------
# 3. Rejection-reason message quality (one per reason)
# ---------------------------------------------------------------------------


def test_reason_multiple_statements():
    assert validate_read_only("SELECT 1; DROP TABLE x") == (
        False,
        "Blocked: multiple statements are not allowed (found 2).",
    )


def test_reason_write_keyword_names_the_keyword():
    ok, reason = validate_read_only("WITH t AS (DELETE FROM u RETURNING *) SELECT * FROM t")
    assert ok is False
    assert reason == "Blocked: write keyword 'DELETE' found (read-only queries only)."


def test_reason_explain_analyze():
    ok, reason = validate_read_only("EXPLAIN ANALYZE DELETE FROM users")
    assert (ok, reason) == (
        False,
        "Blocked: EXPLAIN ANALYZE executes queries — use plain EXPLAIN.",
    )


def test_reason_pragma():
    ok, reason = validate_read_only("PRAGMA table_info(t)")
    assert (ok, reason) == (
        False,
        "Blocked: PRAGMA statements are not allowed (they can change database state).",
    )


def test_reason_leading_keyword_allowlist():
    ok, reason = validate_read_only("FOO BAR")
    assert (ok, reason) == (
        False,
        "Blocked: only read-only statements are allowed (got 'FOO').",
    )


def test_reason_explain_without_statement():
    ok, reason = validate_read_only("EXPLAIN")
    assert (ok, reason) == (False, "Blocked: EXPLAIN must be followed by a statement.")


def test_reason_unbalanced_explain_options():
    ok, reason = validate_read_only("EXPLAIN (FORMAT JSON SELECT 1")
    assert ok is False
    assert "unbalanced parentheses" in reason


def test_reason_does_not_echo_huge_sql():
    """Error must not leak the full statement back when it is huge."""
    huge = "SELECT " + ", ".join(str(i) for i in range(5000)) + "; DROP TABLE x"
    ok, reason = validate_read_only(huge)
    assert ok is False
    assert len(reason) < 200
    assert "DROP TABLE x" not in reason  # payload beyond the cap is not echoed


def test_dialect_argument_is_accepted_and_uniform():
    """dialect is reserved for future use; behaviour is uniform today."""
    for d in ("", "postgresql", "duckdb", "sqlite", "mysql"):
        assert validate_read_only("DELETE FROM t", dialect=d)[0] is False
        assert validate_read_only("SELECT 1", dialect=d)[0] is True


# ---------------------------------------------------------------------------
# 4. Integration: AgentRouter blocks BEFORE any DB access
# ---------------------------------------------------------------------------

BYPASSES = [
    "WITH t AS (DELETE FROM items RETURNING *) SELECT * FROM t",
    "EXPLAIN ANALYZE DELETE FROM items",
    "SELECT 1; DROP TABLE items",
    "PRAGMA table_info(items)",
    "UPDATE items SET label = 'x'",
]


@pytest.fixture()
def router() -> AgentRouter:
    """In-memory SQLite with a known table (mirrors test_result_fidelity)."""
    ex = SQLExecutor()
    ex.register_engine("mem", ":memory:", "sqlite")
    df = pd.DataFrame({"n": range(20), "label": [f"row{i}" for i in range(20)]})
    df.to_sql("items", ex._engines["mem"], index=False, if_exists="replace")
    return AgentRouter(ex)


@pytest.mark.parametrize("sql", BYPASSES)
def test_router_blocks_bypass_without_touching_db(router, monkeypatch, sql):
    """Rejection happens before execute_to_df — the executor is never called."""
    calls: list[str] = []

    def explode(*args, **kwargs):
        calls.append(args[1] if len(args) > 1 else kwargs.get("sql", ""))
        raise AssertionError("executor must not be reached")

    monkeypatch.setattr(router.sql_executor, "execute_to_df", explode)
    result = router.execute_tool("run_sql", {"connection": "mem", "sql": sql})
    assert result["success"] is False
    assert result["error"].startswith("Blocked:")
    assert calls == []


def test_router_blocks_before_connection_lookup():
    """Bypass SQL is rejected even with a bogus connection name — proof the
    guard runs before any engine lookup/connection attempt."""
    ex = SQLExecutor()  # no engines registered at all
    router = AgentRouter(ex)
    result = router.execute_tool(
        "run_sql", {"connection": "nonexistent", "sql": "SELECT 1; DROP TABLE x"}
    )
    assert result["success"] is False
    assert result["error"].startswith("Blocked:")
    assert "not found" not in result["error"]
    # ...while a legit query still fails on the connection (old error path):
    result2 = router.execute_tool(
        "run_sql", {"connection": "nonexistent", "sql": "SELECT 1"}
    )
    assert result2["success"] is False
    assert "not found" in result2["error"]


def test_router_bypass_leaves_table_intact(router):
    """End-to-end: table data survives a barrage of bypass attempts."""
    for sql in BYPASSES:
        res = router.execute_tool("run_sql", {"connection": "mem", "sql": sql})
        assert res["success"] is False, sql
    ok = router.execute_tool("run_sql", {"connection": "mem", "sql": "SELECT * FROM items"})
    assert ok["success"], ok.get("error")
    assert ok["row_count"] == 20


@pytest.mark.parametrize("sql", BACKSLASH_SMUGGLE)
def test_router_blocks_backslash_smuggle_without_touching_db(router, monkeypatch, sql):
    """A-5 e2e: the B-4 smuggle payloads are stopped in the router, before
    the executor is ever reached (second statement never executes)."""
    calls: list[str] = []

    def explode(*args, **kwargs):
        calls.append("called")
        raise AssertionError("executor must not be reached")

    monkeypatch.setattr(router.sql_executor, "execute_to_df", explode)
    res = router.execute_tool("run_sql", {"connection": "mem", "sql": sql})
    assert res["success"] is False
    assert "Blocked:" in res["error"] and "multiple statements" in res["error"]
    assert calls == []


def test_router_success_payload_shape_unchanged(router):
    """Task ① contract: run_sql success payload keys must not change."""
    result = router.execute_tool("run_sql", {"connection": "mem", "sql": "SELECT * FROM items"})
    assert result["success"] is True
    assert set(result) == {"success", "columns", "rows", "row_count", "preview"}
    assert result["columns"] == ["n", "label"]
    assert len(result["rows"]) == 20
    # blocked payload shape stays familiar too:
    bad = router.execute_tool("run_sql", {"connection": "mem", "sql": "DELETE FROM items"})
    assert set(bad) == {"success", "error"}


# ---------------------------------------------------------------------------
# 5. Executor layer: write path gone, read behavior unchanged
# ---------------------------------------------------------------------------


@pytest.fixture()
def ex() -> SQLExecutor:
    executor = SQLExecutor()
    executor.register_engine("mem", ":memory:", "sqlite")
    df = pd.DataFrame({"n": range(10), "label": [f"row{i}" for i in range(10)]})
    df.to_sql("items", executor._engines["mem"], index=False, if_exists="replace")
    return executor


def _count(executor: SQLExecutor) -> int:
    with executor._engines["mem"].connect() as conn:
        from sqlalchemy import text

        return conn.execute(text("SELECT count(*) FROM items")).scalar()


def test_execute_to_df_rejects_write_without_executing(ex):
    """The old fallback ran conn.execute()+commit() for non-read SQL."""
    before = _count(ex)
    with pytest.raises(ValueError, match="Blocked:"):
        ex.execute_to_df("mem", "UPDATE items SET label = 'x'")
    with pytest.raises(ValueError, match="Blocked:"):
        ex.execute_to_df("mem", "DELETE FROM items")
    with pytest.raises(ValueError, match="Blocked:"):
        ex.execute_to_df("mem", "DROP TABLE items")
    with pytest.raises(ValueError, match="Blocked:"):
        ex.execute_to_df("mem", "SELECT 1; DELETE FROM items")  # old fallback bait
    assert _count(ex) == before  # nothing executed, nothing committed
    # and the table still works:
    df = ex.execute_to_df("mem", "SELECT * FROM items")
    assert len(df) == before


@pytest.mark.parametrize("sql", BACKSLASH_SMUGGLE)
def test_execute_to_df_blocks_backslash_smuggle_before_engine(ex, sql):
    """Defense in depth (executor layer): the guard raises before pandas/
    the engine sees the SQL, so the smuggled second statement never runs."""
    before = _count(ex)
    with pytest.raises(ValueError, match="Blocked: multiple statements"):
        ex.execute_to_df("mem", sql)
    with pytest.raises(ValueError, match="Blocked: multiple statements"):
        ex.execute_to_df("mem", sql, auto_limit=False)
    assert _count(ex) == before  # table untouched


def test_execute_to_df_read_path_unchanged(ex):
    """Plain reads still work exactly as before."""
    df = ex.execute_to_df("mem", "SELECT * FROM items")
    assert list(df.columns) == ["n", "label"]
    assert len(df) == 10
    # explicit LIMIT respected:
    assert len(ex.execute_to_df("mem", "SELECT * FROM items LIMIT 3")) == 3


def test_execute_to_df_auto_limit_still_applied(ex):
    """Auto-LIMIT uses default_row_limit (5000 default untouched)."""
    from query_desk.tools.sql_executor import DEFAULT_ROW_LIMIT

    assert DEFAULT_ROW_LIMIT == 5000
    ex.default_row_limit = 5  # small limit so 10 rows trip it
    df = ex.execute_to_df("mem", "SELECT * FROM items")
    assert len(df) == 5  # auto LIMIT kicked in
    # auto_limit=False bypasses LIMIT (but not the guard):
    df_all = ex.execute_to_df("mem", "SELECT * FROM items", auto_limit=False)
    assert len(df_all) == 10
    with pytest.raises(ValueError, match="Blocked:"):
        ex.execute_to_df("mem", "DELETE FROM items", auto_limit=False)


def test_execute_to_df_unknown_connection_still_reports_connection(ex):
    with pytest.raises(ValueError, match="not found"):
        ex.execute_to_df("nope", "SELECT 1")


def test_execute_to_df_validation_runs_before_connection_lookup(ex):
    """Defense in depth ordering: guard error, not connection error."""
    with pytest.raises(ValueError, match="Blocked:"):
        ex.execute_to_df("nope", "DELETE FROM items")

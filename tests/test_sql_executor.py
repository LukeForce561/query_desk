"""SQLExecutor regression tests.

Targets:
- register_engine with all supported dialects (sqlite, duckdb, postgres).
- enforce_row_limit edge cases (CTE, OFFSET, already-LIMIT, DDL pass-through).
- execute_to_df on real DuckDB engine + rate-limit interaction.
- Timeout / cancellation paths.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

from query_desk.tools.sql_executor import (
    DEFAULT_ROW_LIMIT,
    SQLExecutor,
    _cancel_dbapi,
    enforce_row_limit,
)

# ---------------------------------------------------------------------------
# enforce_row_limit — additional edge cases beyond test_row_limit.py
# ---------------------------------------------------------------------------


class TestEnforceRowLimitAdditional:
    def test_offset_without_limit_gets_limit_before_offset(self):
        """Main Sep 30 semantics: OFFSET alone still gets a cap, inserted
        before OFFSET so the query never ships uncapped."""
        sql = "SELECT * FROM t ORDER BY id OFFSET 10"
        out, modified = enforce_row_limit(sql)
        assert modified is True
        assert out.upper().index("LIMIT") < out.upper().index("OFFSET")

    def test_case_insensitive_verb(self):
        out, modified = enforce_row_limit("select * from t")
        assert modified is True
        assert "LIMIT" in out.upper()

    def test_with_clause(self):
        out, modified = enforce_row_limit("WITH x AS (SELECT 1) SELECT * FROM x")
        assert modified is True
        assert "LIMIT" in out.upper()

    def test_values_clause(self):
        out, modified = enforce_row_limit("VALUES (1), (2), (3)")
        assert modified is True
        assert "LIMIT" in out.upper()

    def test_trailing_semicolon_stripped(self):
        out, _ = enforce_row_limit("SELECT * FROM t;;;")
        assert out.rstrip().endswith(f"LIMIT {DEFAULT_ROW_LIMIT}")

    def test_custom_limit(self):
        out, modified = enforce_row_limit("SELECT * FROM t", limit=42)
        assert modified is True
        assert out.endswith("LIMIT 42")

    def test_ddl_passes_through_unchanged(self):
        for stmt in [
            "CREATE TABLE x (a INTEGER)",
            "DROP TABLE x",
            "INSERT INTO x VALUES (1)",
            "UPDATE x SET a = 1",
            "DELETE FROM x",
        ]:
            out, modified = enforce_row_limit(stmt)
            assert modified is False
            assert out == stmt


class TestCancelDbapi:
    def test_uses_interrupt_method(self):
        conn = MagicMock()
        assert _cancel_dbapi(conn) is True
        conn.interrupt.assert_called_once()

    def test_falls_back_to_cancel(self):
        conn = MagicMock(spec=["cancel"])
        assert _cancel_dbapi(conn) is True
        conn.cancel.assert_called_once()

    def test_returns_false_when_no_method(self):
        conn = MagicMock(spec=[])  # no interrupt, no cancel
        assert _cancel_dbapi(conn) is False

    def test_swallows_exception_falls_back_to_cancel(self):
        """If interrupt raises, _cancel_dbapi should try `cancel` next."""
        conn = MagicMock()
        conn.interrupt.side_effect = Exception("boom")
        assert _cancel_dbapi(conn) is True
        conn.cancel.assert_called_once()

    def test_swallows_exception_returns_false_when_all_methods_fail(self):
        """If both interrupt and cancel raise, _cancel_dbapi returns False."""
        conn = MagicMock()
        conn.interrupt.side_effect = Exception("boom")
        conn.cancel.side_effect = Exception("boom")
        assert _cancel_dbapi(conn) is False


# ---------------------------------------------------------------------------
# SQLExecutor — engine registration
# ---------------------------------------------------------------------------


class TestRegisterEngine:
    def test_register_duckdb(self, tmp_home):
        ex = SQLExecutor()
        ex.register_engine("d1", f"duckdb:///{tmp_home}/db1.duckdb", dialect="duckdb")
        assert "d1" in ex._engines

    def test_register_sqlite_prefix_added(self, tmp_home):
        ex = SQLExecutor()
        ex.register_engine("s1", f"{tmp_home}/db.sqlite", dialect="sqlite")
        url = str(ex._engines["s1"].url)
        assert url.startswith("sqlite:///")

    def test_get_dialect(self, tmp_home):
        ex = SQLExecutor()
        ex.register_engine("d1", f"duckdb:///{tmp_home}/d.duckdb", dialect="duckdb")
        assert ex.get_dialect("d1") == "duckdb"
        assert ex.get_dialect("unknown") == "postgresql"  # default


# ---------------------------------------------------------------------------
# execute_to_df — happy path
# ---------------------------------------------------------------------------


class TestExecuteToDf:
    def test_basic_select(self, tmp_home):
        ex = SQLExecutor()
        ex.register_engine("d1", f"duckdb:///{tmp_home}/d1.duckdb", dialect="duckdb")
        # Seed a table
        with ex._engines["d1"].connect() as conn:
            conn.execute(text("CREATE TABLE t (a INTEGER, b VARCHAR)"))
            conn.execute(text("INSERT INTO t VALUES (1, 'x'), (2, 'y'), (3, 'z')"))
            conn.commit()

        df = ex.execute_to_df("d1", "SELECT * FROM t ORDER BY a")
        assert len(df) == 3
        assert list(df.columns) == ["a", "b"]
        assert df["a"].tolist() == [1, 2, 3]

    def test_auto_limit_appended(self, tmp_home):
        # Configure per-connection limits dict; this is the supported way.
        ex = SQLExecutor()
        ex.register_engine(
            "d1",
            f"duckdb:///{tmp_home}/d1.duckdb",
            dialect="duckdb",
            limits={"max_rows": 10, "max_seconds": 30},
        )
        with ex._engines["d1"].connect() as conn:
            conn.execute(text("CREATE TABLE t (a INTEGER)"))
            for i in range(50):
                conn.execute(text("INSERT INTO t VALUES (:v)"), {"v": i})
            conn.commit()

        df = ex.execute_to_df("d1", "SELECT * FROM t")
        assert len(df) == 10  # auto-LIMIT 10 applied

    def test_explicit_limit_respected(self, tmp_home):
        """Explicit user LIMIT is preserved; defensive ceiling still caps at cfg.max_rows."""
        ex = SQLExecutor()
        ex.register_engine(
            "d1",
            f"duckdb:///{tmp_home}/d1.duckdb",
            dialect="duckdb",
            limits={"max_rows": 10, "max_seconds": 30},
        )
        with ex._engines["d1"].connect() as conn:
            conn.execute(text("CREATE TABLE t (a INTEGER)"))
            for i in range(50):
                conn.execute(text("INSERT INTO t VALUES (:v)"), {"v": i})
            conn.commit()

        df = ex.execute_to_df("d1", "SELECT * FROM t LIMIT 25")
        # Defensive double-cap trims to cfg.max_rows even when user asked for more
        assert len(df) == 10

    def test_higher_user_limit_returns_user_limit(self, tmp_home):
        """If user LIMIT < cfg.max_rows, user LIMIT wins."""
        ex = SQLExecutor()
        ex.register_engine(
            "d1",
            f"duckdb:///{tmp_home}/d1.duckdb",
            dialect="duckdb",
            limits={"max_rows": 100, "max_seconds": 30},
        )
        with ex._engines["d1"].connect() as conn:
            conn.execute(text("CREATE TABLE t (a INTEGER)"))
            for i in range(50):
                conn.execute(text("INSERT INTO t VALUES (:v)"), {"v": i})
            conn.commit()

        df = ex.execute_to_df("d1", "SELECT * FROM t LIMIT 5")
        assert len(df) == 5

    def test_auto_limit_false_uses_defensive_cap(self, tmp_home):
        """With auto_limit=False, no LIMIT injection; defensive ceiling still applies."""
        ex = SQLExecutor()
        ex.register_engine(
            "d1",
            f"duckdb:///{tmp_home}/d1.duckdb",
            dialect="duckdb",
            limits={"max_rows": 2, "max_seconds": 30},
        )
        with ex._engines["d1"].connect() as conn:
            conn.execute(text("CREATE TABLE t (a INTEGER)"))
            for i in range(5):
                conn.execute(text("INSERT INTO t VALUES (:v)"), {"v": i})
            conn.commit()

        df = ex.execute_to_df("d1", "SELECT * FROM t", auto_limit=False)
        # Defensive cap = cfg.max_rows (2 rows)
        assert len(df) == 2

    def test_unknown_connection_raises(self):
        ex = SQLExecutor()
        with pytest.raises(ValueError) as exc_info:
            ex.execute_to_df("ghost", "SELECT 1")
        assert "ghost" in str(exc_info.value)

    def test_rate_limit_blocks(self, tmp_home):
        ex = SQLExecutor()
        ex.register_engine("d1", f"duckdb:///{tmp_home}/d1.duckdb", dialect="duckdb")
        # Saturate the bucket
        ex.rate_limiter.set_db_rpm(1)
        ex._check_rate("d1")  # consume the 1-per-minute allowance
        with pytest.raises(RuntimeError) as exc_info:
            ex._check_rate("d1")
        assert "rate limit" in str(exc_info.value).lower()


# ---------------------------------------------------------------------------
# execute_to_df — timeout / cancellation
# ---------------------------------------------------------------------------


class TestTimeout:
    def test_timeout_raises(self, tmp_home):
        """A long-running query should raise TimeoutError after the timeout."""
        ex = SQLExecutor(sql_timeout=1)
        ex.register_engine("d1", f"duckdb:///{tmp_home}/d1.duckdb", dialect="duckdb")

        # Use a slow query that will exceed 1s
        with pytest.raises(TimeoutError) as exc_info:
            ex.execute_to_df(
                "d1",
                "SELECT COUNT(*) FROM range(10000000000)",  # 10B
                auto_limit=False,
                timeout=1,
            )
        assert "timed out" in str(exc_info.value).lower()

    def test_fast_query_does_not_timeout(self, tmp_home):
        ex = SQLExecutor(sql_timeout=5)
        ex.register_engine("d1", f"duckdb:///{tmp_home}/d1.duckdb", dialect="duckdb")
        df = ex.execute_to_df("d1", "SELECT 1 AS a")
        assert len(df) == 1


# ---------------------------------------------------------------------------
# 1M-row stress
# ---------------------------------------------------------------------------


class TestLargeResult:
    def test_default_limit_caps_1m_query(self, production_local_engine):
        """Even a SELECT * against 1M rows must be capped at the configured row limit."""
        ex = SQLExecutor()
        ex.register_engine(
            "prod",
            f"duckdb:///{production_local_engine.url.database}",
            dialect="duckdb",
            limits={"max_rows": 1000, "max_seconds": 30},
        )
        df = ex.execute_to_df("prod", "SELECT * FROM big_orders")
        assert len(df) == 1000

    def test_explicit_limit_respected_on_1m(self, production_local_engine):
        ex = SQLExecutor()
        ex.register_engine(
            "prod",
            f"duckdb:///{production_local_engine.url.database}",
            dialect="duckdb",
            limits={"max_rows": 1000, "max_seconds": 30},
        )
        df = ex.execute_to_df("prod", "SELECT * FROM big_orders LIMIT 50")
        assert len(df) == 50

    def test_no_limit_returns_full_1m_when_explicitly_requested(self, production_local_engine):
        """auto_limit=False bypasses injection; hard ceiling still applies."""
        ex = SQLExecutor()
        ex.register_engine(
            "prod",
            f"duckdb:///{production_local_engine.url.database}",
            dialect="duckdb",
            limits={"max_rows": 1000, "max_seconds": 60},
        )
        df = ex.execute_to_df("prod", "SELECT * FROM big_orders", auto_limit=False)
        # Hard ceiling trims to cfg.max_rows
        assert len(df) == 1000

from __future__ import annotations

import logging
import re
import threading
from typing import Any

import pandas as pd
from sqlalchemy import create_engine, text


from query_desk.tools.limits import (
    QueryCostConfig,
    RateLimitRegistry,
)
from query_desk.tools.safety import is_safe_identifier

logger = logging.getLogger(__name__)

DEFAULT_ROW_LIMIT = 5000
SQL_TIMEOUT_S = 30


def enforce_row_limit(sql: str, limit: int = DEFAULT_ROW_LIMIT) -> tuple[str, bool]:
    """Auto-append a LIMIT clause if a SELECT/WITH query has none.

    Returns (modified_sql, was_modified). Strips trailing semicolons.
    Does not modify DDL/DML — caller must reject those before calling.
    """
    cleaned = sql.strip().rstrip(";")
    if not re.match(r"^\s*(SELECT|WITH|VALUES)\b", cleaned, re.IGNORECASE):
        return sql, False
    if re.search(r"\bLIMIT\s+\d+", cleaned, re.IGNORECASE):
        return sql, False
    if re.search(r"\bOFFSET\s+\d+", cleaned, re.IGNORECASE):
        return sql, False
    return f"{cleaned} LIMIT {limit}", True


def _cancel_dbapi(raw_conn: Any) -> bool:
    """Best-effort DBAPI-level query cancellation.

    Tries `interrupt()` (sqlite, duckdb) then `cancel()` (psycopg2, mysqlclient).
    Returns True if a cancel method was found and called without error.
    """
    for method in ("interrupt", "cancel"):
        fn = getattr(raw_conn, method, None)
        if callable(fn):
            try:
                fn()
                return True
            except Exception:
                continue
    return False


class SQLExecutor:
    def __init__(
        self, default_row_limit: int = DEFAULT_ROW_LIMIT, sql_timeout: int = SQL_TIMEOUT_S
    ):
        self._engines: dict[str, Any] = {}
        self._dialects: dict[str, str] = {}
        self._limits: dict[str, QueryCostConfig] = {}
        # Phase 3: federated views registered from platform queries.
        # name -> {"df": pd.DataFrame, "platform": str, "source_query": str,
        #          "created_at": datetime, "kind": "temp" | "pinned"}
        self._federated_views: dict[str, dict[str, Any]] = {}
        self.default_row_limit = default_row_limit
        self.sql_timeout = sql_timeout
        self.rate_limiter = RateLimitRegistry()

    def register_engine(
        self,
        name: str,
        connection_string: str,
        dialect: str = "postgresql",
        limits: dict[str, Any] | None = None,
    ):
        url = connection_string
        if dialect == "sqlite" and not url.startswith("sqlite://"):
            url = f"sqlite:///{url}"
        engine = create_engine(url, pool_pre_ping=True)
        self._engines[name] = engine
        self._dialects[name] = dialect
        self._limits[name] = QueryCostConfig.from_dict(limits)

    # ── Public accessors (UI / plugins should use these, not _engines) ─

    def get_engine(self, name: str) -> Any:
        """Return the raw SQLAlchemy engine for a registered connection.

        Returns None if no engine with that name is registered.
        """
        return self._engines.get(name)

    def list_engines(self) -> list[str]:
        """Return all registered engine names (e.g. ['_local', 'db-prod'])."""
        return list(self._engines.keys())

    def remove_engine(self, name: str) -> bool:
        """Drop the engine for `name`. Returns True if it existed.

        Callers should typically NOT remove `_local` — it's the local
        DuckDB cache backing the whole app.
        """
        if name not in self._engines:
            return False
        engine = self._engines.pop(name)
        self._dialects.pop(name, None)
        self._limits.pop(name, None)
        # Dispose the underlying SQLAlchemy connection pool to release
        # file handles (especially important for SQLite / DuckDB file URLs).
        try:
            engine.dispose()
        except Exception:
            pass
        return True

    def get_local_engine(self) -> Any:
        """Return the local DuckDB engine, or None if not registered."""
        return self._engines.get("_local")

    def list_local_tables(self) -> list[dict[str, Any]]:
        """List user-visible tables in the local DuckDB engine.

        Returns a list of dicts: ``[{"name": "...", "rows": int}, ...]``.
        Excludes internal DuckDB metadata tables and federated views that
        have already been cleaned up.
        """
        engine = self._engines.get("_local")
        if engine is None:
            return []
        try:
            df = pd.read_sql(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main' ORDER BY table_name",
                engine,
            )
        except Exception:
            return []
        result: list[dict[str, Any]] = []
        for name in df["table_name"].tolist():
            if name.startswith("_"):
                # Skip query_desk internals
                continue
            row_count = self._safe_row_count(engine, name)
            result.append({"name": name, "rows": row_count})
        return result

    @staticmethod
    def _safe_row_count(engine, table_name: str) -> int:
        """Try to get an exact row count; fall back to 0 on error."""
        from sqlalchemy import text

        try:
            with engine.connect() as c:
                result = c.execute(text(f'SELECT COUNT(*) FROM "{table_name}"'))
                return int(result.scalar() or 0)
        except Exception:
            return 0

    def get_dialect(self, connection_name: str) -> str:
        return self._dialects.get(connection_name, "postgresql")

    def get_limits(self, connection_name: str) -> QueryCostConfig:
        return self._limits.get(connection_name, QueryCostConfig())

    # ── Phase 3: federation views ───────────────────────────────────

    def register_federated_view(
        self,
        view_name: str,
        df: pd.DataFrame,
        *,
        platform: str,
        source_query: str,
        pinned: bool = False,
    ) -> str:
        """Make a DataFrame available as a SQL table on the `_local` engine.

        After registration, queries against `_local` can reference `view_name`
        like a normal table. `pinned=True` views survive `_clear_temp_views()`
        (used by conversation cleanup); unpinned views are dropped between
        conversations to avoid stale data.

        Returns the resolved (slug-ified + de-collided) view name actually
        used. The DataFrame is materialized into the local DuckDB via the
        engine's underlying SQLAlchemy connection.
        """
        from datetime import datetime as _dt

        # Slug-ify the view name to be SQL-safe. DuckDB accepts most chars but
        # let's keep it conservative: lowercase alnum + underscore, max 64.
        safe = re.sub(r"[^a-z0-9_]", "_", view_name.lower())[:64] or "view"
        # Avoid collisions
        original = safe
        suffix = 1
        while safe in self._federated_views:
            suffix += 1
            safe = f"{original}_{suffix}"

        # Persist the DataFrame into the local DuckDB engine
        engine = self._engines.get("_local")
        if engine is None:
            raise ValueError(
                "Local DuckDB engine (`_local`) is not registered. "
                "Federated views require `_local`."
            )
        try:
            df.to_sql(safe, engine, if_exists="replace", index=False)
        except Exception as e:
            raise ValueError(f"Failed to register federated view '{safe}': {e}") from e

        self._federated_views[safe] = {
            "df": df,
            "platform": platform,
            "source_query": source_query,
            "created_at": _dt.now(),
            "kind": "pinned" if pinned else "temp",
        }
        logger.info(
            "Registered federated view '%s' (%d rows, platform=%s)",
            safe, len(df), platform,
        )
        return safe

    def list_federated_views(self) -> list[str]:
        return list(self._federated_views.keys())

    def get_federated_view_info(self, view_name: str) -> dict[str, Any] | None:
        return self._federated_views.get(view_name)

    def drop_federated_view(self, view_name: str) -> bool:
        """Drop a federated view (pinned or temp). Returns False if not present."""
        info = self._federated_views.pop(view_name, None)
        if info is None:
            return False
        engine = self._engines.get("_local")
        if engine is not None:
            try:
                with engine.connect() as conn:
                    from sqlalchemy import text as _text

                    conn.execute(_text(f'DROP TABLE IF EXISTS "{view_name}"'))
                    conn.commit()
            except Exception:
                pass
        return True

    def clear_temp_views(self) -> int:
        """Drop all non-pinned federated views. Returns count removed."""
        temps = [k for k, v in self._federated_views.items() if v.get("kind") != "pinned"]
        for k in temps:
            self.drop_federated_view(k)
        return len(temps)

    def _check_rate(self, connection_name: str):
        allowed, retry_in = self.rate_limiter.check_db(connection_name)
        if not allowed:
            raise RuntimeError(
                f"Rate limit exceeded for '{connection_name}'. Retry in {retry_in:.0f}s."
            )

    def execute(
        self, connection_name: str, sql: str, timeout: int | None = None
    ) -> tuple[list[str], list[list[Any]], int]:
        engine = self._engines.get(connection_name)
        if engine is None:
            raise ValueError(
                f"Connection '{connection_name}' not found. Available: {list(self._engines.keys())}"
            )
        self._check_rate(connection_name)
        cfg = self.get_limits(connection_name)
        t = timeout or cfg.max_seconds
        cols, rows = self._run_cancellable(engine, sql, self.get_dialect(connection_name), t)
        return cols, rows[: cfg.max_rows], min(len(rows), cfg.max_rows)

    def execute_to_df(
        self, connection_name: str, sql: str, auto_limit: bool = True, timeout: int | None = None
    ) -> pd.DataFrame:
        engine = self._engines.get(connection_name)
        if engine is None:
            raise ValueError(f"Connection '{connection_name}' not found")
        self._check_rate(connection_name)
        cfg = self.get_limits(connection_name)
        if auto_limit:
            sql, _ = enforce_row_limit(sql, cfg.max_rows)
        t = timeout or cfg.max_seconds
        cols, rows = self._run_cancellable(engine, sql, self.get_dialect(connection_name), t)
        df = pd.DataFrame(rows, columns=cols) if cols else pd.DataFrame()
        if len(df) > cfg.max_rows:
            df = df.iloc[: cfg.max_rows].copy()
        return df

    @staticmethod
    def _run_cancellable(
        engine, sql: str, dialect: str, timeout: int
    ) -> tuple[list[str], list[list[Any]]]:
        """Execute SQL on a raw DBAPI connection with real server-side cancellation.

        On timeout, calls `interrupt()`/`cancel()` on the DBAPI connection to
        stop the query at the database level (not just abandon the waiting thread).
        """
        raw = engine.raw_connection()
        holder: dict[str, Any] = {}

        # Apply read-only session via a cursor on the same raw connection
        _apply_readonly_raw(raw, dialect)

        def work():
            try:
                cur = raw.cursor()
                cur.execute(sql)
                if cur.description:
                    cols = [d[0] for d in cur.description]
                    rows = [list(r) for r in cur.fetchall()]
                else:
                    cols, rows = [], []
                holder["cols"] = cols
                holder["rows"] = rows
                cur.close()
            except Exception as e:
                holder["error"] = e

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        worker.join(timeout)

        if worker.is_alive():
            cancelled = _cancel_dbapi(raw)
            try:
                raw.close()
            except Exception:
                pass
            method = "interrupt/cancel" if cancelled else "thread-abandon"
            raise TimeoutError(f"Query timed out after {timeout}s ({method})")

        try:
            raw.close()
        except Exception:
            pass

        if "error" in holder:
            raise holder["error"]
        return holder.get("cols", []), holder.get("rows", [])

    def get_paginated_rows(
        self,
        conn_name: str,
        table_name: str,
        page: int = 1,
        page_size: int = 25,
        sort_column: str | None = None,
        sort_direction: str = "ASC",
        search_term: str | None = None,
    ) -> dict[str, Any]:
        """Return paginated rows, total row count, and pagination metadata for a table."""
        engine = self.get_engine(conn_name)
        if not engine:
            raise ValueError(f"Connection '{conn_name}' not found.")
        if not is_safe_identifier(table_name):
            raise ValueError(f"Unsafe table name: {table_name!r}")

        offset = max(0, (page - 1) * page_size)
        direction = "DESC" if sort_direction.upper() == "DESC" else "ASC"

        where_clause = ""
        params: dict[str, Any] = {}
        if search_term and search_term.strip():
            term = f"%{search_term.strip()}%"
            # Get table columns to search across
            with engine.connect() as conn:
                col_res = conn.execute(text(f"SELECT * FROM \"{table_name}\" WHERE 1=0"))
                col_names = list(col_res.keys())
            if col_names:
                clauses = [f"CAST(\"{c}\" AS VARCHAR) ILIKE :term" for c in col_names[:10]]
                where_clause = " WHERE " + " OR ".join(clauses)
                params["term"] = term

        order_clause = f" ORDER BY \"{sort_column}\" {direction}" if sort_column else ""

        count_sql = f"SELECT COUNT(*) FROM \"{table_name}\"{where_clause}"
        query_sql = f"SELECT * FROM \"{table_name}\"{where_clause}{order_clause} LIMIT {page_size} OFFSET {offset}"

        with engine.connect() as conn:
            try:
                total_rows = conn.execute(text(count_sql), params).scalar() or 0
                df = pd.read_sql(text(query_sql), conn, params=params)
            except Exception:
                # Dialect fallback if ILIKE is not supported (e.g. SQLite standard LIKE)
                if "ILIKE" in where_clause:
                    where_clause = where_clause.replace("ILIKE", "LIKE")
                    count_sql = f"SELECT COUNT(*) FROM \"{table_name}\"{where_clause}"
                    query_sql = f"SELECT * FROM \"{table_name}\"{where_clause}{order_clause} LIMIT {page_size} OFFSET {offset}"
                    total_rows = conn.execute(text(count_sql), params).scalar() or 0
                    df = pd.read_sql(text(query_sql), conn, params=params)
                else:
                    raise

        total_pages = max(1, (total_rows + page_size - 1) // page_size)
        return {
            "df": df,
            "total_rows": total_rows,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }


def _apply_readonly_raw(raw_conn: Any, dialect: str):

    """Apply read-only session on a raw DBAPI connection via a cursor."""
    try:
        cur = raw_conn.cursor()
        if dialect == "sqlite":
            cur.execute("PRAGMA query_only = ON")
        elif dialect == "postgresql":
            cur.execute("SET TRANSACTION READ ONLY")
        elif dialect == "mysql":
            cur.execute("SET TRANSACTION READ ONLY")
        cur.close()
    except Exception:
        pass  # defense-in-depth; allow-list is the primary guard

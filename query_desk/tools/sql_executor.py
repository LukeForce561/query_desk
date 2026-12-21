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
from query_desk.tools.sql_guard import validate_read_only

logger = logging.getLogger(__name__)

DEFAULT_ROW_LIMIT = 5000
SQL_TIMEOUT_S = 30


def _mask_spans(sql: str) -> tuple[str, bool]:
    """Blank out comments AND quoted literals (same length as input) so
    LIMIT/OFFSET detection only sees clauses the engine will actually
    execute (task ⑦ fix 7a + B-11 comment safety).

    Returns ``(masked, ends_open)``:

    - ``masked`` — same length as ``sql``; every comment/literal region is
      spaces, so keyword positions map 1:1 back onto the original string.
    - ``ends_open`` — the input ends INSIDE an unterminated span (a
      trailing ``-- ...`` line comment that runs to EOF, or an
      unterminated ``/* ... `` / quote). Appending at end-of-string would
      land INSIDE that span: after a trailing line comment the appended
      ``LIMIT`` would be commented out — a fake cap that reports
      ``modified=True`` while the query runs uncapped (B-11's defect).
      ``enforce_row_limit`` therefore appends on a fresh line in that
      case (a newline escapes line comments).

    Degradation for unterminated input: ``enforce_row_limit`` cannot
    reject queries (it is not a guard), so unterminated spans mask to EOF
    and flag ``ends_open`` — detection then sees no keywords (append on a
    new line). For an unterminated block comment/quote the input is
    already invalid SQL (the read-only guard rejects it upstream), so a
    newline append never makes it worse.

    Span rules — chosen for the row-limit role; deliberately different
    from ``sql_guard._mask`` where that masker's safety direction is
    inverted:

    - ``--`` starts a line comment unconditionally (PostgreSQL/SQLite/
      DuckDB semantics — both app engines treat ``5--3`` as ``5`` with
      ``--3`` commented). sql_guard's whitespace-after-``--`` rule exists
      to *see more* under MySQL; for DETECTION the danger is inverted:
      seeing a keyword inside ``--x LIMIT 99`` suppresses the cap on
      every supported engine. Over-masking here only ever risks a
      redundant second LIMIT under a dialect we don't target — never an
      uncapped table.
    - Block comments nest (PostgreSQL; duckdb nests too, sqlite does
      not). Assuming nesting errs toward appending a (redundant) LIMIT,
      never toward suppression.
    - ``/*!``/``/*+`` executable comments ARE masked here — sql_guard
      keeps them visible to see more; a row-limit detector that sees
      more *suppresses* more, the dangerous direction.
    - NOT handled (accepted residuals, identical to pre-fix behavior —
      exotic, dialect-specific, and no app code path generates them):
      PostgreSQL ``$$...$$`` / ``$tag$...$tag$`` dollar-quoted literals
      (a LIMIT keyword inside one still counts → can suppress the cap on
      PG), MySQL ``#`` line comments, and MySQL backslash escapes
      (``'a\\'`` — irrelevant to PG/SQLite/DuckDB, which treat
      backslash as a literal character, which is what this masker
      assumes).
    """
    out = list(sql)
    n = len(sql)
    i = 0

    def blank(start: int, end: int) -> None:
        for k in range(start, end):
            out[k] = " "

    while i < n:
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            if j == -1:
                blank(i, n)
                return "".join(out), True  # line comment runs to EOF
            blank(i, j)
            i = j  # the newline itself is real whitespace
            continue
        if sql.startswith("/*", i):
            depth = 1
            j = i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth += 1
                    j += 2
                elif sql.startswith("*/", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            if depth:
                blank(i, n)
                return "".join(out), True  # unterminated block comment
            blank(i, j)
            i = j
            continue
        c = sql[i]
        if c in "'\"`":
            quote = c
            j = i + 1
            closed = False
            while j < n:
                if sql[j] == quote:
                    if j + 1 < n and sql[j + 1] == quote:
                        j += 2  # doubled-quote escape ('' / "")
                        continue
                    j += 1
                    closed = True
                    break
                j += 1
            if not closed:
                blank(i, n)
                return "".join(out), True  # unterminated literal
            blank(i, j)
            i = j
            continue
        i += 1
    return "".join(out), False


def enforce_row_limit(sql: str, limit: int = DEFAULT_ROW_LIMIT) -> tuple[str, bool]:
    """Auto-append a LIMIT clause if a SELECT/WITH/VALUES query has none.

    Returns (modified_sql, was_modified). DDL/DML and already-LIMITed
    queries come back byte-identical (caller must reject writes before
    calling — the read-only guard does).

    Task ⑦ fixes (incl. B-11's comment-safety correction):
    - Trailing ``;``/whitespace runs are normalized first, so
      ``"SELECT 1 ; ;"`` → ``"SELECT 1 LIMIT 5000"`` (never a stray ``;``
      followed by a bogus second statement). A real ``;`` that the raw
      rstrip cannot see because a trailing comment follows it is dropped
      too (``"SELECT * FROM t; -- note"`` used to keep the ``;``, so the
      appended LIMIT either fell inside the comment or opened a second
      statement — both uncapped/invalid).
    - Comments AND string literals are masked (same length) before the
      LIMIT/OFFSET keyword checks, so keywords the engine will not
      execute can neither suppress the cap nor trigger a bogus OFFSET
      insertion. Before B-11: ``SELECT * FROM t -- LIMIT 99`` counted as
      limited (comment-based cap bypass) and ``SELECT ... -- OFFSET 10``
      fired the insertion, placing ``LIMIT`` inside the comment — both
      executed UNCAPPED while reporting ``modified=True``.
    - The append position is never inside a comment: if the statement
      ends inside a comment (trailing ``-- ...`` line comment or an
      unterminated ``/* ... */``), the clause goes on a NEW line —
      ``"... -- tail\\nLIMIT 5000"`` — which escapes the line comment;
      otherwise a plain `` LIMIT n`` is appended (after a closed block
      comment that is outside it, e.g. ``... /* c */ LIMIT 5000``).
    - Leading comments no longer defeat the statement-type anchor: they
      are masked to spaces, so a commented SELECT still gets its LIMIT.
    - Real OFFSET-without-LIMIT gets ``LIMIT <n>`` inserted BEFORE the
      OFFSET clause — ``LIMIT`` must precede ``OFFSET`` in PostgreSQL/
      DuckDB/SQLite; naive append would be invalid. Comment-embedded
      OFFSET is not a real clause and falls through to the append path.
    """
    cleaned = sql.strip().rstrip("; \t\n\r\f\v")
    masked, ends_open = _mask_spans(cleaned)
    if not re.match(r"\s*(SELECT|WITH|VALUES)\b", masked, re.IGNORECASE):
        return sql, False
    if re.search(r"\bLIMIT\s+\d+", masked, re.IGNORECASE):
        return sql, False
    # Real trailing ';' hidden behind a trailing comment (raw rstrip stops
    # at the comment text): drop it so the append cannot start a second
    # statement. Walk back over masked whitespace — comment/literal chars
    # are already blanked there, so an unblanked ';' is a real separator;
    # stop at the first real token.
    k = len(cleaned) - 1
    drop: set[int] = set()
    while k >= 0 and masked[k] in " \t\n\r\f\v;":
        if masked[k] == ";":
            drop.add(k)
        k -= 1
    if drop:
        cleaned = "".join(ch for idx, ch in enumerate(cleaned) if idx not in drop)
    off = re.search(r"\bOFFSET\s+\d+", masked, re.IGNORECASE)
    if off:
        # masked == same length as cleaned before the tail-only drop, and
        # the drop only removed characters AFTER the last real token (the
        # OFFSET digits), so off.start() still maps 1:1
        return f"{cleaned[: off.start()]}LIMIT {limit} {cleaned[off.start():]}", True
    if ends_open:
        # A space-appended LIMIT would land inside the trailing comment
        # (commented out → fake cap). A fresh line escapes line comments;
        # for unterminated block comments/literals the input is invalid
        # anyway (guard rejects it upstream) and a newline is never worse.
        return f"{cleaned}\nLIMIT {limit}", True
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
        self, default_row_limit: int | None = None, sql_timeout: int = SQL_TIMEOUT_S
    ):
        self._engines: dict[str, Any] = {}
        self._dialects: dict[str, str] = {}
        self._limits: dict[str, QueryCostConfig] = {}
        # Phase 3: federated views registered from platform queries.
        # name -> {"df": pd.DataFrame, "platform": str, "source_query": str,
        #          "created_at": datetime, "kind": "temp" | "pinned"}
        self._federated_views: dict[str, dict[str, Any]] = {}
        # Two row-limit systems meet here (merge reconciliation):
        # - canvas: per-connection QueryCostConfig.max_rows (limits.py),
        #   set via register_engine(limits=...), is the supported cap and
        #   the defensive ceiling on every result;
        # - main: executor-wide default_row_limit is the auto-LIMIT value.
        # An explicitly supplied/assigned default_row_limit therefore acts
        # as an additional ceiling on the auto-LIMIT (see
        # _effective_row_limit), while the untouched default leaves the
        # per-connection config fully in charge (incl. max_rows > 5000).
        self._default_row_limit = (
            DEFAULT_ROW_LIMIT if default_row_limit is None else default_row_limit
        )
        self._default_row_limit_explicit = default_row_limit is not None
        self.sql_timeout = sql_timeout
        self.rate_limiter = RateLimitRegistry()

    @property
    def default_row_limit(self) -> int:
        return self._default_row_limit

    @default_row_limit.setter
    def default_row_limit(self, value: int) -> None:
        self._default_row_limit = value
        self._default_row_limit_explicit = True

    def _effective_row_limit(self, cfg: QueryCostConfig) -> int:
        """Auto-LIMIT value for a connection with cost config ``cfg``."""
        if self._default_row_limit_explicit:
            return min(cfg.max_rows, self._default_row_limit)
        return cfg.max_rows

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
        # Canvas execution runs the query on a worker thread
        # (_run_cancellable) so it can be interrupted on timeout, and the
        # pooled connection is checked out on the calling thread. SQLite's
        # default check_same_thread=True makes that cursor creation raise
        # ProgrammingError — and for :memory: databases the pooled
        # connection IS the database, so it cannot be recreated in the
        # worker. Allow cross-thread use; each checkout is still used by
        # one query at a time (plus interrupt() on timeout).
        connect_args = (
            {"check_same_thread": False}
            if dialect == "sqlite" or url.startswith("sqlite:")
            else {}
        )
        engine = create_engine(url, pool_pre_ping=True, connect_args=connect_args)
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
        """Run ONE read query; return (columns, rows, row_count).

        Defense in depth (main, task ③): the layered read-only guard
        (``sql_guard.validate_read_only``) runs here too, before the
        engine lookup / rate limiter, so no caller can push a non-read
        statement through this method. There is no write/commit fallback
        — rejected SQL and database errors propagate to the caller.
        Rows are defensively capped at the per-connection
        ``cfg.max_rows`` ceiling.
        """
        ok, reason = validate_read_only(sql)
        if not ok:
            raise ValueError(reason)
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
        self,
        connection_name_or_sql: str | None = None,
        sql: str | None = None,
        auto_limit: bool = True,
        timeout: int | None = None,
        *,
        connection_name: str | None = None,
    ) -> pd.DataFrame:
        """Run ONE read query and return the full result as a DataFrame.

        Defense in depth (main, task ③): the layered read-only guard
        (``sql_guard.validate_read_only``) runs here too, before anything
        touches the engine — before the connection lookup and the rate
        limiter — so no caller (unguarded or future) can push a non-read
        statement through this method. The old fallback that executed
        SQL and ``commit()``-ed it when the read failed is gone; guard
        rejections and database errors always propagate to the caller.

        Canvas behavior kept: per-connection rate limit, cost config
        (``cfg.max_rows`` defensive ceiling even with
        ``auto_limit=False``; ``cfg.max_seconds`` default timeout),
        cancellable execution on a read-only session, and the complete
        (not preview-capped) frame. The comment-safe
        ``enforce_row_limit`` auto-LIMIT uses ``_effective_row_limit``
        (per-connection cap, additionally bounded by an explicitly set
        ``default_row_limit``).

        Call forms: ``execute_to_df(connection, sql)`` (agent router,
        tests) and ``execute_to_df(sql, connection_name=connection)``
        (app.py ``_run_saved_query``).
        """
        if connection_name is not None and sql is None:
            # app.py form: SQL positional, connection by keyword.
            sql = connection_name_or_sql
        elif connection_name is not None and connection_name_or_sql is not None:
            raise TypeError("execute_to_df got multiple values for 'connection_name'")
        elif connection_name is None:
            connection_name = connection_name_or_sql
        # Remaining form: connection_name=... and sql=... both by keyword.
        if connection_name is None or sql is None:
            raise TypeError(
                "execute_to_df requires a connection name and SQL, e.g. "
                "execute_to_df(connection, sql)"
            )
        ok, reason = validate_read_only(sql)
        if not ok:
            raise ValueError(reason)
        engine = self._engines.get(connection_name)
        if engine is None:
            raise ValueError(f"Connection '{connection_name}' not found")
        self._check_rate(connection_name)
        cfg = self.get_limits(connection_name)
        if auto_limit:
            sql, _ = enforce_row_limit(sql, self._effective_row_limit(cfg))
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
        if sort_column is not None and not is_safe_identifier(sort_column):
            raise ValueError(f"Unsafe sort column: {sort_column!r}")

        page = int(page)
        page_size = int(page_size)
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

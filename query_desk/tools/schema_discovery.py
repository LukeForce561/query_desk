from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from sqlalchemy import create_engine, inspect, text


def _quick_row_count(conn, dialect: str, table: str) -> int | None:
    """Best-effort fast row count from database metadata (an ESTIMATE — the
    stats behind it can be stale until ANALYZE/autovacuum/vacuum runs).

    Returns None when no estimate is available (or the dialect isn't listed);
    the caller then falls back to an exact COUNT(*) via `_count_table`.
    """
    try:
        if dialect == "duckdb":
            # duckdb_tables().estimated_size = estimated number of ROWS
            # (0 for an empty table; never relied on to be exact).
            row = conn.execute(
                text("SELECT estimated_size FROM duckdb_tables() WHERE table_name = :t"),
                {"t": table},
            ).first()
            if row and row[0] is not None:
                return int(row[0])
        elif dialect == "postgresql":
            row = conn.execute(
                text("SELECT n_live_tup FROM pg_stat_user_tables WHERE relname = :t"),
                {"t": table},
            ).first()
            if row:
                return int(row[0])
        elif dialect == "mysql":
            row = conn.execute(
                text(
                    "SELECT TABLE_ROWS FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t"
                ),
                {"t": table},
            ).first()
            if row and row[0] is not None:
                return int(row[0])
    except Exception:
        pass
    return None


def _count_table(conn, dialect: str, table: str) -> int:
    """Exact row count via `SELECT COUNT(*)` — an UNCAPPED full scan (no LIMIT,
    no 1M cap). Only reached when `_quick_row_count` has no estimate for the
    dialect/table. Returns 0 if the query fails (e.g. identifier quoting the
    dialect rejects)."""
    try:
        return int(conn.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar())
    except Exception:
        return 0


def _resolve_row_count(conn, dialect: str, table: str) -> int:
    """Estimate first, exact COUNT(*) as the fallback."""
    estimate = _quick_row_count(conn, dialect, table)
    return estimate if estimate is not None else _count_table(conn, dialect, table)


def _list_tables(engine, dialect: str) -> list[str]:
    """List table names, holding at most ONE pooled connection, and release it
    before returning so the parallel phase never competes with an open cursor
    (critical for capacity-1 pools)."""
    if dialect == "duckdb":
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'main'"
                )
            ).fetchall()
            return [r[0] for r in rows]
    inspector = inspect(engine)
    tables = inspector.get_table_names()
    if not tables:
        tables = inspector.get_view_names()
    return tables


def discover_schema(
    connection_string: str,
    dialect: str = "postgresql",
    max_tables: int = 100,
    engine: Any | None = None,
    parallel: bool = True,
) -> list[dict[str, Any]]:
    """Discover schema for a connection.

    If `engine` is provided, reuses it (avoids DuckDB file-lock conflicts) and
    never disposes or mutates it — callers (app.py/sidebar.py) share that
    engine with the live app. Otherwise creates a fresh engine and disposes it
    in `finally`.

    Thread safety: SQLAlchemy engines are thread-safe but individual
    `Connection` objects are NOT, so the table list is fetched first (and its
    connection released), then every `_per_table` call checks out its OWN
    connection from the engine's pool for the duration of that one table.
    No connection is ever shared across threads, and no thread ever holds one
    connection while waiting on another — so even a caller-built engine with a
    capacity-1 pool only serializes workers (bounded by the pool's timeout)
    instead of deadlocking. Default pools (size 5 + 10 overflow) comfortably
    serve the max 8 workers.
    """
    own_engine = engine is None
    if own_engine:
        engine = create_engine(connection_string, pool_pre_ping=True)
    try:
        tables = _list_tables(engine, dialect)[:max_tables]

        def _per_table(table: str) -> dict[str, Any]:
            try:
                if dialect == "duckdb":
                    with engine.connect() as conn:
                        columns = conn.execute(
                            text(
                                "SELECT column_name, data_type FROM information_schema.columns "
                                "WHERE table_name = :t"
                            ),
                            {"t": table},
                        ).fetchall()
                        cols = [{"name": c[0], "type": c[1]} for c in columns]
                        row_count = _resolve_row_count(conn, dialect, table)
                else:
                    # inspect() acquires/releases its own pooled connection
                    # internally; do not hold one across it.
                    cols = [
                        {"name": c["name"], "type": str(c["type"])}
                        for c in inspect(engine).get_columns(table)
                    ]
                    with engine.connect() as conn:
                        row_count = _resolve_row_count(conn, dialect, table)
                return {"table": table, "columns": cols, "row_count": row_count}
            except Exception as e:
                return {"table": table, "columns": [], "row_count": 0, "error": str(e)}

        schemas: list[dict[str, Any]] = []
        if parallel and len(tables) > 4:
            with ThreadPoolExecutor(max_workers=min(8, len(tables))) as ex:
                futures = {ex.submit(_per_table, t): t for t in tables}
                for fut in as_completed(futures):
                    schemas.append(fut.result())
        else:
            for t in tables:
                schemas.append(_per_table(t))

        # as_completed yields in completion order — sort so output is stable
        # (error entries keep {"table", "columns", "row_count", "error"} and
        # sort on their "table" key like the rest).
        schemas.sort(key=lambda s: s.get("table", ""))
        return schemas
    except Exception as e:
        return [{"error": str(e)}]
    finally:
        if own_engine:
            try:
                engine.dispose()
            except Exception:
                pass


def format_schema_for_prompt(schemas: list[dict[str, Any]]) -> str:
    parts = []
    for s in schemas:
        if "error" in s:
            continue
        cols = ", ".join(f"{c['name']} ({c['type']})" for c in s.get("columns", []))
        parts.append(f"  - {s['table']} ({s.get('row_count', 0)} rows): [{cols}]")
    return "Available tables:\n" + "\n".join(parts)

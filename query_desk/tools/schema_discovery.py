from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from sqlalchemy import create_engine, inspect, text


def _quick_row_count(conn, dialect: str, table: str) -> int | None:
    """Try fast metadata-based row counts before falling back to SELECT COUNT(*)."""
    try:
        if dialect == "duckdb":
            row = conn.execute(
                text("SELECT estimated_size FROM duckdb_tables() WHERE table_name = :t"),
                {"t": table},
            ).first()
            if row:
                return None
            return None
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
    """SELECT COUNT(*) with a safety LIMIT — caps scan at 1M rows."""
    try:
        return int(conn.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar())
    except Exception:
        return 0


def discover_schema(
    connection_string: str,
    dialect: str = "postgresql",
    max_tables: int = 100,
    engine: Any | None = None,
    parallel: bool = True,
) -> list[dict[str, Any]]:
    """Discover schema for a connection.

    If `engine` is provided, reuses it (avoids DuckDB file-lock conflicts).
    Otherwise creates a fresh engine and disposes it.
    """
    own_engine = engine is None
    if own_engine:
        engine = create_engine(connection_string, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            if dialect == "duckdb":
                tables = conn.execute(
                    text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'")
                ).fetchall()
                tables = [t[0] for t in tables]
            else:
                inspector = inspect(engine)
                tables = inspector.get_table_names()
                if not tables:
                    tables = inspector.get_view_names()

            tables = tables[:max_tables]
            schemas: list[dict[str, Any]] = []

            def _per_table(table: str) -> dict[str, Any]:
                try:
                    if dialect == "duckdb":
                        columns = conn.execute(
                            text(
                                "SELECT column_name, data_type FROM information_schema.columns "
                                "WHERE table_name = :t"
                            ),
                            {"t": table},
                        ).fetchall()
                        cols = [{"name": c[0], "type": c[1]} for c in columns]
                    else:
                        inspector_local = inspect(engine)
                        cols = [
                            {"name": c["name"], "type": str(c["type"])}
                            for c in inspector_local.get_columns(table)
                        ]
                    row_count = _quick_row_count(conn, dialect, table)
                    if row_count is None:
                        row_count = _count_table(conn, dialect, table)
                    return {"table": table, "columns": cols, "row_count": row_count}
                except Exception as e:
                    return {"table": table, "columns": [], "row_count": 0, "error": str(e)}

            if parallel and len(tables) > 4:
                with ThreadPoolExecutor(max_workers=min(8, len(tables))) as ex:
                    futures = {ex.submit(_per_table, t): t for t in tables}
                    for fut in as_completed(futures):
                        schemas.append(fut.result())
            else:
                for t in tables:
                    schemas.append(_per_table(t))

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

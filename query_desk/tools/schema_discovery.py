from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from sqlalchemy import create_engine, inspect, text

logger = logging.getLogger(__name__)

ROW_COUNT_CAP = 1_000_000


def _quick_row_count(conn, dialect: str, table: str) -> int | None:
    """Try fast metadata-based row counts before falling back to SELECT COUNT(*).

    Returns None when no fast path is available (caller then uses _count_table).
    """
    try:
        if dialect == "duckdb":
            row = conn.execute(
                text("SELECT estimated_size FROM duckdb_tables() WHERE table_name = :t"),
                {"t": table},
            ).first()
            if row and row[0] is not None:
                return int(row[0])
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
    except Exception as e:
        logger.debug("Schema row count failed: %s", e)
    return None


def _count_table(conn, dialect: str, table: str, cap: int = ROW_COUNT_CAP) -> int:
    """SELECT COUNT(*) with a scan cap.

    Wraps the table in a subquery bounded by `cap` rows so discovery never
    full-scans a 100M-row table. Tables larger than `cap` report exactly `cap`
    (good enough magnitude for schema context); smaller tables get exact counts.
    """
    try:
        return int(
            conn.execute(
                text(f'SELECT COUNT(*) FROM (SELECT 1 FROM "{table}" LIMIT {cap}) t')
            ).scalar()
        )
    except Exception:
        return 0


def _fetch_sample(conn, table: str, columns: list[dict], sample_size: int = 3) -> list[dict] | None:
    """Return a small sample of rows, redacting PII column values."""
    from query_desk.data.suggestions import has_pii

    try:
        rows = conn.execute(text(f'SELECT * FROM "{table}" LIMIT {sample_size}')).fetchall()
        if not rows:
            return None
        pii_cols = set(has_pii(columns))
        sample = []
        for row in rows:
            sample.append(
                {
                    c["name"]: "[REDACTED]" if c["name"] in pii_cols else row[i]
                    for i, c in enumerate(columns)
                }
            )
        return sample
    except Exception as e:
        logger.debug("Schema discovery failed: %s", e)
        return None


def _duckdb_table_metadata(conn, table: str) -> dict[str, Any]:
    """Collect richer schema metadata for a DuckDB table."""
    columns = conn.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = :t"
        ),
        {"t": table},
    ).fetchall()
    cols = [{"name": c[0], "type": c[1], "nullable": c[2]} for c in columns]

    # Primary key via constraints
    pk_rows = conn.execute(
        text(
            "SELECT kcu.column_name FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu "
            "ON tc.constraint_name = kcu.constraint_name AND tc.table_name = kcu.table_name "
            "WHERE tc.table_name = :t AND tc.constraint_type = 'PRIMARY KEY'"
        ),
        {"t": table},
    ).fetchall()
    pks = [r[0] for r in pk_rows]

    # Foreign keys via information_schema.referential_constraints
    fks = []
    try:
        fk_rows = conn.execute(
            text(
                "SELECT kcu.column_name, ccu.table_name AS referenced_table, ccu.column_name AS referenced_column "
                "FROM information_schema.referential_constraints rc "
                "JOIN information_schema.key_column_usage kcu ON rc.constraint_name = kcu.constraint_name "
                "JOIN information_schema.constraint_column_usage ccu ON rc.unique_constraint_name = ccu.constraint_name "
                "WHERE kcu.table_name = :t"
            ),
            {"t": table},
        ).fetchall()
        for r in fk_rows:
            fks.append({"columns": [r[0]], "referred_table": r[1], "referred_columns": [r[2]]})
    except Exception:
        pass

    # Indexes
    indexes = []
    try:
        idx_rows = conn.execute(
            text("SELECT index_name, is_unique FROM duckdb_indexes() WHERE table_name = :t"),
            {"t": table},
        ).fetchall()
        for r in idx_rows:
            indexes.append({"name": r[0], "unique": bool(r[1]), "columns": []})
    except Exception:
        pass

    sample = _fetch_sample(conn, table, cols)
    return {
        "columns": cols,
        "primary_keys": pks,
        "foreign_keys": fks,
        "indexes": indexes,
        "sample": sample,
    }


def _sqlalchemy_table_metadata(inspector, table: str, conn) -> dict[str, Any]:
    """Collect richer schema metadata using the SQLAlchemy inspector."""
    raw_cols = inspector.get_columns(table)
    cols = [
        {"name": c["name"], "type": str(c["type"]), "nullable": c.get("nullable", True)}
        for c in raw_cols
    ]

    pk = inspector.get_pk_constraint(table)
    pks = pk.get("constrained_columns", []) if pk else []

    fks = []
    for fk in inspector.get_foreign_keys(table):
        fks.append(
            {
                "columns": fk.get("constrained_columns", []),
                "referred_table": fk.get("referred_table", ""),
                "referred_columns": fk.get("referred_columns", []),
            }
        )

    indexes = [
        {
            "name": idx.get("name", ""),
            "unique": idx.get("unique", False),
            "columns": idx.get("column_names", []),
        }
        for idx in inspector.get_indexes(table)
    ]

    sample = _fetch_sample(conn, table, cols)
    return {
        "columns": cols,
        "primary_keys": pks,
        "foreign_keys": fks,
        "indexes": indexes,
        "sample": sample,
    }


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
                    text(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
                    )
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
                        meta = _duckdb_table_metadata(conn, table)
                    else:
                        inspector_local = inspect(engine)
                        meta = _sqlalchemy_table_metadata(inspector_local, table, conn)

                    row_count = _quick_row_count(conn, dialect, table)
                    if row_count is None:
                        row_count = _count_table(conn, dialect, table)
                    return {"table": table, "row_count": row_count, **meta}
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

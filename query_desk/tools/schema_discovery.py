from __future__ import annotations

from typing import Any

from sqlalchemy import create_engine, inspect, text


def discover_schema(connection_string: str, dialect: str = "postgresql", max_tables: int = 100) -> list[dict[str, Any]]:
    try:
        engine = create_engine(connection_string, pool_pre_ping=True)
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

            schemas = []
            for table in tables[:max_tables]:
                try:
                    if dialect == "duckdb":
                        columns = conn.execute(
                            text(f"SELECT column_name, data_type FROM information_schema.columns WHERE table_name = '{table}'")
                        ).fetchall()
                        cols = [{"name": c[0], "type": c[1]} for c in columns]
                        row_count = conn.execute(text(f"SELECT COUNT(*) FROM \"{table}\"")).scalar()
                    else:
                        inspector = inspect(engine)
                        cols = [{"name": c["name"], "type": str(c["type"])} for c in inspector.get_columns(table)]
                        row_count = conn.execute(text(f"SELECT COUNT(*) FROM \"{table}\"")).scalar()
                    schemas.append({
                        "table": table,
                        "columns": cols,
                        "row_count": row_count,
                    })
                except Exception:
                    schemas.append({"table": table, "columns": [], "row_count": 0})
        engine.dispose()
        return schemas
    except Exception as e:
        return [{"error": str(e)}]


def format_schema_for_prompt(schemas: list[dict[str, Any]]) -> str:
    parts = []
    for s in schemas:
        if "error" in s:
            continue
        cols = ", ".join(f"{c['name']} ({c['type']})" for c in s.get("columns", []))
        parts.append(f"  - {s['table']} ({s.get('row_count', 0)} rows): [{cols}]")
    return "Available tables:\n" + "\n".join(parts)

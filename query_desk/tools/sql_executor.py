from __future__ import annotations

import re
from typing import Any

import pandas as pd
from sqlalchemy import create_engine, text


DEFAULT_ROW_LIMIT = 5000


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


class SQLExecutor:
    def __init__(self, default_row_limit: int = DEFAULT_ROW_LIMIT):
        self._engines: dict[str, Any] = {}
        self.default_row_limit = default_row_limit

    def register_engine(self, name: str, connection_string: str, dialect: str = "postgresql"):
        url = connection_string
        if dialect == "sqlite" and not url.startswith("sqlite://"):
            url = f"sqlite:///{url}"
        engine = create_engine(url, pool_pre_ping=True)
        self._engines[name] = engine

    def execute(self, connection_name: str, sql: str) -> tuple[list[str], list[list[Any]], int]:
        engine = self._engines.get(connection_name)
        if engine is None:
            raise ValueError(f"Connection '{connection_name}' not found. Available: {list(self._engines.keys())}")
        with engine.connect() as conn:
            result = conn.execute(text(sql))
            conn.commit()
            if result.returns_rows:
                columns = list(result.keys())
                rows = [list(row) for row in result.fetchall()]
                return columns, rows, len(rows)
            return [], [], 0

    def execute_to_df(self, connection_name: str, sql: str, auto_limit: bool = True) -> pd.DataFrame:
        engine = self._engines.get(connection_name)
        if engine is None:
            raise ValueError(f"Connection '{connection_name}' not found")
        try:
            if auto_limit:
                sql, _ = enforce_row_limit(sql, self.default_row_limit)
            return pd.read_sql(sql, engine)
        except Exception as read_err:
            if re.search(r'\b(SELECT|WITH|SHOW|DESCRIBE|EXPLAIN|PRAGMA|VALUES)\b', sql.strip(), re.IGNORECASE):
                raise
            try:
                with engine.connect() as conn:
                    conn.execute(text(sql))
                    conn.commit()
                return pd.DataFrame()
            except Exception:
                raise read_err

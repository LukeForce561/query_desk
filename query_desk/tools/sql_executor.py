from __future__ import annotations

from typing import Any

import pandas as pd
from sqlalchemy import create_engine, text


class SQLExecutor:
    def __init__(self):
        self._engines: dict[str, Any] = {}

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

    def execute_to_df(self, connection_name: str, sql: str) -> pd.DataFrame:
        engine = self._engines.get(connection_name)
        if engine is None:
            raise ValueError(f"Connection '{connection_name}' not found")
        try:
            return pd.read_sql(sql, engine)
        except Exception as read_err:
            import re
            if re.search(r'\b(SELECT|WITH|SHOW|DESCRIBE|EXPLAIN|PRAGMA|VALUES)\b', sql.strip(), re.IGNORECASE):
                raise
            try:
                with engine.connect() as conn:
                    conn.execute(text(sql))
                    conn.commit()
                return pd.DataFrame()
            except Exception:
                raise read_err

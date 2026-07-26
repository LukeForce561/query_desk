from __future__ import annotations

from typing import Any

from sqlalchemy import create_engine, text

from query_desk.models import Connection, DBConnectionConfig


class ConnectionManager:
    def __init__(self):
        self._engines: dict[str, Any] = {}

    def _build_url(self, config: DBConnectionConfig) -> str:
        return config.connection_string

    def connect(self, config: DBConnectionConfig) -> Connection:
        url = self._build_url(config)
        engine = create_engine(url, pool_pre_ping=True)
        self._engines[config.name] = engine
        conn = Connection(
            name=config.name, dialect=config.dialect, connection_string=config.connection_string
        )
        return conn

    def get_engine(self, name: str) -> Any | None:
        return self._engines.get(name)

    def execute(self, connection_name: str, sql: str) -> tuple[list[str], list[list[Any]], int]:
        engine = self._engines.get(connection_name)
        if engine is None:
            raise ValueError(f"Connection '{connection_name}' not found")
        with engine.connect() as conn:
            result = conn.execute(text(sql))
            columns = list(result.keys())
            rows = [list(row) for row in result.fetchall()]
            return columns, rows, len(rows)

    @staticmethod
    def normalize_url(connection_string: str, dialect: str = "") -> str:
        url = connection_string.strip()
        if dialect == "sqlite" and not url.startswith("sqlite://"):
            if url.startswith("/"):
                url = f"sqlite:///{url}"
            else:
                url = f"sqlite:///{url}"
        if dialect == "duckdb" and "://" not in url:
            url = f"duckdb:///{url}"
        return url

    def test_connection(self, connection_string: str, dialect: str = "") -> tuple[bool, str]:
        try:
            url = self.normalize_url(connection_string, dialect)
            engine = create_engine(url, pool_pre_ping=True)
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            engine.dispose()
            return True, "Connected"
        except Exception as e:
            msg = str(e)
            if "No module named" in msg:
                missing = msg.split("'")[1] if "'" in msg else msg
                return False, f"Missing driver: `pip install {missing}`"
            return False, msg

    def close(self, name: str):
        engine = self._engines.pop(name, None)
        if engine:
            engine.dispose()

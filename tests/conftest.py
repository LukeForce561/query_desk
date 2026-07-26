"""Shared pytest fixtures and configuration for QueryDesk tests."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
from sqlalchemy import create_engine

from query_desk.db import ConversationStore
from tests._data_factory import (
    big_table as _big_table,
)
from tests._data_factory import (
    insert_big_in_batches,
    small_samples,
)


@pytest.fixture
def tmp_home(tmp_path, monkeypatch):
    """Redirect ~/.querydesk/ to a temp dir so tests don't touch user data."""
    home = tmp_path
    monkeypatch.setenv("HOME", str(home))
    qdesk = home / ".querydesk"
    qdesk.mkdir(parents=True, exist_ok=True)
    from query_desk import db as db_module

    monkeypatch.setattr(db_module, "DEFAULT_DB_DIR", qdesk)
    return qdesk


@pytest.fixture
def tmp_store(tmp_home):
    """A ConversationStore pointed at a temp DuckDB file."""
    store = ConversationStore(db_path=str(tmp_home / "store.duckdb"))
    yield store
    store.close()


@pytest.fixture
def fake_sql_executor():
    """A minimal SQLExecutor stand-in: configurable _engines and execute_to_df."""
    executor = MagicMock()
    executor._engines = {}
    executor.rate_limiter = MagicMock()
    executor.rate_limiter.check_db.return_value = (True, 0.0)
    executor.rate_limiter.check_llm.return_value = (True, 0.0)
    return executor


@pytest.fixture
def sample_df() -> pd.DataFrame:
    """A small DataFrame for tool tests."""
    return pd.DataFrame(
        {
            "category": ["A", "B", "A", "B", "A"],
            "value": [10, 20, 30, 40, 50],
            "date": pd.to_datetime(
                ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
            ),
        }
    )


# ---------------------------------------------------------------------------
# Production-scale fixtures (deterministic, isolated to tmp_home)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def big_orders_df() -> pd.DataFrame:
    """Session-scoped 1M-row orders frame (deterministic)."""
    return _big_table("big_orders")


@pytest.fixture(scope="session")
def big_events_df() -> pd.DataFrame:
    """Session-scoped 1M-row events frame (deterministic)."""
    return _big_table("big_events")


@pytest.fixture
def sample_engine(tmp_home) -> Any:
    """DuckDB engine with only the 3 deterministic small samples."""
    engine = create_engine(f"duckdb:///{tmp_home}/local_cache.duckdb")
    for name, df in small_samples().items():
        df.to_sql(name, engine, if_exists="replace", index=False)
    yield engine
    engine.dispose()


@pytest.fixture
def production_local_engine(tmp_home, big_orders_df, big_events_df) -> Any:
    """DuckDB engine with 3 small samples + 2 × 1M-row stress tables.

    All under ``tmp_home`` so user data is untouched.
    """
    engine = create_engine(f"duckdb:///{tmp_home}/local_cache.duckdb")
    for name, df in small_samples().items():
        df.to_sql(name, engine, if_exists="replace", index=False)
    insert_big_in_batches(big_orders_df, "big_orders", engine)
    insert_big_in_batches(big_events_df, "big_events", engine)
    yield engine
    engine.dispose()

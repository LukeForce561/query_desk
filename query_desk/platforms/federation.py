"""Helpers for federating platform query results into the local DuckDB engine.

Phase 3: After a platform query returns a DataFrame, register it as a SQL
table on `_local` so subsequent `run_sql` queries can JOIN it with SQL data.
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)


def get_local_engine():
    """Return the active SQLExecutor's `_local` engine, or None.

    Honors the same module-level state used by `query_desk.platforms.store`:
    callers set the engine via `set_active_engine(engine)` (set in app.py).
    """
    return _state.engine


def set_active_engine(engine: Any) -> None:
    """Register the local SQLAlchemy engine used by SQLExecutor."""
    _state.engine = engine


class _FederationState:
    engine: Any = None


_state = _FederationState()


def pin_platform_result(
    df: pd.DataFrame,
    *,
    view_name: str,
    platform: str,
    source_query: str,
    pinned: bool = True,
) -> str | None:
    """Materialize a DataFrame as a federated view.

    Returns the actual view name used (slug-ified + de-collided), or None
    if federation is unavailable (no engine registered).
    """
    engine = _state.engine
    if engine is None:
        logger.warning("Federation unavailable — no engine registered")
        return None
    try:
        from query_desk.tools.sql_executor import SQLExecutor

        # Reuse the executor if the engine was registered via one; otherwise
        # write via the raw engine.
        executor = _state.executor
        if executor is not None and isinstance(executor, SQLExecutor):
            executor.register_federated_view(
                view_name=view_name,
                df=df,
                platform=platform,
                source_query=source_query,
                pinned=pinned,
            )
            # Find the resolved name from the registry
            for k in executor.list_federated_views():
                info = executor.get_federated_view_info(k) or {}
                if info.get("source_query") == source_query and info.get("platform") == platform:
                    return k
        else:
            # Direct write path — used in tests / headless contexts.
            import re

            safe = re.sub(r"[^a-z0-9_]", "_", view_name.lower())[:64] or "view"
            df.to_sql(safe, engine, if_exists="replace", index=False)
            return safe
    except Exception as e:
        logger.warning("Failed to pin federated view: %s", e)
        return None


def set_active_executor(executor: Any) -> None:
    """Register the active SQLExecutor (preferred over raw engine for federation)."""
    _state.executor = executor
    # Convenience: register the executor's local engine too.
    try:
        _state.engine = executor._engines.get("_local") if executor else None
    except Exception:
        pass


# Append to state class
_FederationState.executor = None

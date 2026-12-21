"""Shared Streamlit session-state helpers.

Lives BELOW `query_desk.app` (orchestrator) and `query_desk.ui.sidebar`
(UI) in the dependency graph: this module must never import from
`query_desk.app` or `query_desk.ui`. Both of those import from here —
that one-way edge is what replaces the old lazy app ⇄ sidebar cycle.

Named `state` (not `session`) because it is a collection of free
functions over `st.session_state`, not a Session abstraction/class.

Canvas-first additions kept here: per-conversation connection tracking
(`last_conn_by_conv`, via `_set_last(..., connection=...)` /
`_get_last_conn`) and last-result persistence through the store, plus
the sample-loading / saved-query / connection-registration helpers the
sidebar needs (previously lazy-imported from `app`).
"""
from __future__ import annotations

import logging

import pandas as pd
import streamlit as st

from query_desk.db import DEFAULT_DB_DIR
from query_desk.tools.schema_discovery import discover_schema

logger = logging.getLogger("query_desk")

LOCAL_CACHE_DB = str(DEFAULT_DB_DIR / "local_cache.duckdb")

_OLLAMA_CACHE_TTL_S = 30


def _set_last(df, sql: str, conv_id: str, connection: str | None = None):
    st.session_state.last_df_by_conv[conv_id] = df
    st.session_state.last_sql_by_conv[conv_id] = sql
    if connection:
        if "last_conn_by_conv" not in st.session_state:
            st.session_state.last_conn_by_conv = {}
        st.session_state.last_conn_by_conv[conv_id] = connection
    # Persist so results survive page refresh
    try:
        st.session_state.store.save_last_result(conv_id, sql, df)
    except Exception:
        pass


def _get_last(conv_id: str):
    df = st.session_state.last_df_by_conv.get(conv_id)
    sql = st.session_state.last_sql_by_conv.get(conv_id)
    if df is None:
        # Fall back to persisted result on refresh / conversation switch
        store = st.session_state.get("store")
        persisted = store.get_last_result(conv_id) if store is not None else None
        if persisted:
            df, sql = persisted
            st.session_state.last_df_by_conv[conv_id] = df
            st.session_state.last_sql_by_conv[conv_id] = sql
    return df, sql


def _get_last_conn(conv_id: str) -> str | None:
    """Connection the conversation's last result came from, if tracked."""
    return st.session_state.get("last_conn_by_conv", {}).get(conv_id)


def _refresh_local_schema():
    """Re-discover the _local DuckDB schema and update the store."""
    engine = st.session_state.sql_executor._engines.get("_local")
    if engine is None:
        return
    schema_data = discover_schema(f"duckdb:///{LOCAL_CACHE_DB}", "duckdb", engine=engine)
    conns = st.session_state.store.list_connections()
    duck_conn = next((c for c in conns if c.name == "_local"), None)
    if duck_conn:
        duck_conn.schema_snapshot = schema_data
        st.session_state.store.add_connection(duck_conn)


def _ollama_models_cached() -> list[str] | None:
    """Return installed Ollama model names, cached for TTL seconds.

    Returns None if Ollama is not reachable. Cache prevents hitting Ollama
    on every chat message.
    """
    import time
    now = time.time()
    cached = st.session_state.get("ollama_cache")
    if cached and (now - cached["ts"]) < _OLLAMA_CACHE_TTL_S:
        return cached["models"]
    try:
        import ollama
        resp = ollama.Client().list()
        models = [m.model for m in getattr(resp, "models", [])]
    except Exception:
        models = None
    st.session_state["ollama_cache"] = {"ts": now, "models": models}
    return models


# ---------------------------------------------------------------------------
# Helpers shared by app + sidebar (moved out of app.py to break the cycle)
# ---------------------------------------------------------------------------

def _run_saved_query(sql: str, connection: str) -> pd.DataFrame:
    """Execute a saved query through the registered SQLExecutor."""
    executor = st.session_state.sql_executor
    return executor.execute_to_df(sql, connection_name=connection)


def _existing_local_table_names() -> set[str]:
    """Names of all tables currently in _local DuckDB."""
    names: set[str] = set()
    conns = st.session_state.store.list_connections()
    for c in conns:
        if c.name == "_local" and c.schema_snapshot:
            for s in c.schema_snapshot:
                if "table" in s:
                    names.add(s["table"])
    return names


def _load_samples(force: bool = False) -> bool:
    """Load all sample datasets into the _local DuckDB engine.

    If `force` is False and any sample would overwrite a user table with the
    same name, returns False without loading. Caller must check the return
    value and either confirm or skip.
    """
    engine = st.session_state.sql_executor._engines.get("_local")
    if engine is None:
        return False
    from query_desk.data.samples import SAMPLE_TABLE_NAMES

    existing = _existing_local_table_names()
    collisions = [t for t in SAMPLE_TABLE_NAMES if t in existing]
    if collisions and not force:
        return False
    try:
        from query_desk.data.samples import load_all_into

        load_all_into(engine)
        _refresh_local_schema()
        return True
    except Exception as e:
        st.error(f"Failed to load samples: {e}")
        return False


def _load_single_sample(label: str, force: bool = False) -> bool:
    engine = st.session_state.sql_executor._engines.get("_local")
    if engine is None:
        return False
    try:
        from query_desk.data.samples import get_sample, safe_table_name

        df = get_sample(label)
        if df is None:
            return False
        tname = safe_table_name(label)
        if tname in _existing_local_table_names() and not force:
            return False
        # Drop first, then append: pandas' if_exists="replace" reflects
        # the existing table through SQLAlchemy, which breaks on
        # duckdb_engine (pg_catalog.pg_collation binder error).
        from sqlalchemy import text

        quoted = '"' + tname.replace('"', '""') + '"'
        with engine.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {quoted}"))
        df.to_sql(tname, engine, if_exists="append", index=False)
        _refresh_local_schema()
        return True
    except Exception as e:
        st.error(f"Failed to load sample: {e}")
        return False


def _has_local_tables() -> bool:
    """Check whether _local DuckDB has any user/sample tables."""
    conns = st.session_state.store.list_connections()
    for c in conns:
        if c.name == "_local" and c.schema_snapshot:
            real = [s for s in c.schema_snapshot if "table" in s and "error" not in s]
            if real:
                return True
    return False


def _register_connection_engine(name: str) -> bool:
    """Register a single persisted connection by name. Returns True on success."""
    from query_desk.tools.connection_manager import ConnectionManager

    store = st.session_state.store
    sql_executor = st.session_state.sql_executor
    conn = next((c for c in store.list_connections() if c.name == name), None)
    if not conn or conn.name == "_local":
        return False
    try:
        normalized = ConnectionManager.normalize_url(conn.connection_string, conn.dialect)
        sql_executor.register_engine(conn.name, normalized, conn.dialect)
        return True
    except Exception as e:
        logger.warning("Could not register connection '%s': %s", name, e)
        return False

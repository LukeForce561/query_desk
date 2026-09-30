"""Shared Streamlit session-state helpers.

Lives BELOW `query_desk.app` (orchestrator) and `query_desk.ui.sidebar`
(UI) in the dependency graph: this module must never import from
`query_desk.app` or `query_desk.ui`. Both of those import from here —
that one-way edge is what replaces the old lazy app ⇄ sidebar cycle.

Named `state` (not `session`) because it is a collection of free
functions over `st.session_state`, not a Session abstraction/class.
"""
from __future__ import annotations

import streamlit as st

from query_desk.db import DEFAULT_DB_DIR
from query_desk.tools.schema_discovery import discover_schema


LOCAL_CACHE_DB = str(DEFAULT_DB_DIR / "local_cache.duckdb")

_OLLAMA_CACHE_TTL_S = 30


def _set_last(df, sql: str, conv_id: str):
    st.session_state.last_df_by_conv[conv_id] = df
    st.session_state.last_sql_by_conv[conv_id] = sql


def _get_last(conv_id: str):
    df = st.session_state.last_df_by_conv.get(conv_id)
    sql = st.session_state.last_sql_by_conv.get(conv_id)
    return df, sql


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

"""Slide-over Schema Explorer drawer.

Introspects the active database connection (SQL via
``tools.schema_discovery.discover_schema``) with a 30-second cache, plus
a deterministic mock fallback for platform connections (Salesforce,
HubSpot, Stripe, Zendesk) until real descriptors ship.

Public surface:
    render_schema_drawer(store) -> None
"""
from __future__ import annotations

import time
from typing import Any

import streamlit as st

from query_desk.db import ConversationStore
from query_desk.tools.schema_discovery import discover_schema


_SCHEMA_CACHE_TTL_S = 30
_CACHE_KEY = "_schema_cache"


def _cache_get(conn_name: str) -> list[dict] | None:
    cache = st.session_state.get(_CACHE_KEY) or {}
    entry = cache.get(conn_name)
    if not entry:
        return None
    if (time.time() - entry["ts"]) > _SCHEMA_CACHE_TTL_S:
        return None
    return entry["data"]


def _cache_set(conn_name: str, data: list[dict] | None) -> None:
    cache = dict(st.session_state.get(_CACHE_KEY) or {})
    cache[conn_name] = {"ts": time.time(), "data": data}
    st.session_state[_CACHE_KEY] = cache


def _get_sql_schema(conn_name: str, store: ConversationStore) -> list[dict] | None:
    """Discover schema for SQL connections, honoring the 30s cache."""
    cached = _cache_get(conn_name)
    if cached is not None:
        return cached

    conn = next((c for c in store.list_connections() if c.name == conn_name), None)
    if conn is None:
        return None

    engine = st.session_state.get("sql_executor")
    engine_obj = engine._engines.get(conn_name) if engine else None
    try:
        data = discover_schema(conn.connection_string, conn.dialect, engine=engine_obj)
    except Exception:
        data = None
    _cache_set(conn_name, data)
    return data


def _mock_sql_schema() -> list[dict]:
    """Last-resort fallback when discovery fails for a SQL connection."""
    return [
        {
            "table": "customers",
            "row_count": 150,
            "columns": [
                {"name": "id", "type": "INTEGER PK"},
                {"name": "name", "type": "VARCHAR"},
                {"name": "email", "type": "VARCHAR"},
            ],
        },
        {
            "table": "sales_orders",
            "row_count": 1436,
            "columns": [
                {"name": "order_id", "type": "INTEGER PK"},
                {"name": "customer_id", "type": "INTEGER"},
                {"name": "amount", "type": "DECIMAL"},
            ],
        },
        {
            "table": "web_events",
            "row_count": 315,
            "columns": [
                {"name": "event_id", "type": "INTEGER"},
                {"name": "timestamp", "type": "TIMESTAMP"},
                {"name": "url", "type": "VARCHAR"},
            ],
        },
    ]


def _mock_platform_schema(name: str, platform_kind: str) -> list[dict]:
    """Baseline mock for platform connections until real descriptors ship."""
    table_map = {
        "salesforce": [
            ("Account", ["Id (TEXT PK)", "Name (TEXT)", "Industry (TEXT)"]),
            ("Opportunity", ["Id (TEXT PK)", "StageName (TEXT)", "Amount (NUMERIC)"]),
        ],
        "hubspot": [
            ("Contacts", ["vid (TEXT PK)", "email (TEXT)", "firstname (TEXT)"]),
            ("Companies", ["companyId (TEXT PK)", "name (TEXT)", "domain (TEXT)"]),
        ],
        "zendesk": [
            ("Tickets", ["id (TEXT PK)", "subject (TEXT)", "status (TEXT)"]),
        ],
        "stripe": [
            ("Charges", ["id (TEXT PK)", "amount (NUMERIC)", "currency (TEXT)"]),
            ("Customers", ["id (TEXT PK)", "email (TEXT)", "name (TEXT)"]),
        ],
    }
    tables = table_map.get(platform_kind.lower(), [("objects", ["id (TEXT PK)"])])
    return [
        {
            "table": tname,
            "row_count": 0,
            "columns": [{"name": c.split(" ", 1)[0], "type": c.split(" ", 1)[1] if " " in c else "TEXT"} for c in cols],
        }
        for tname, cols in tables
    ]


def _resolve_schema(conn_name: str, store: ConversationStore) -> tuple[list[dict], str]:
    """Return ``(schema, source_label)`` for the active connection."""
    platforms = {p.name: p for p in store.list_platform_connections()}
    if conn_name in platforms:
        platform = platforms[conn_name]
        kind = getattr(platform, "platform", "unknown")
        return _mock_platform_schema(conn_name, kind), f"mock:{kind}"

    schema = _get_sql_schema(conn_name, store)
    if schema is None:
        return _mock_sql_schema(), "mock:fallback"
    return schema, "discover_schema"


def _render_entry(entry: dict[str, Any]) -> None:
    if not isinstance(entry, dict) or "error" in entry:
        return
    table = entry.get("table") or "?"
    row_count = entry.get("row_count", 0)
    cols = entry.get("columns", [])
    with st.expander(f"📋 {table} ({row_count:,} rows)"):
        for c in cols:
            name = c.get("name", "?")
            ctype = c.get("type", "?")
            st.markdown(f"- `{name}`: *{ctype}*")
        if st.button(f"Preview `{table}`", key=f"schema_preview_{table}"):
            st.session_state["pending_prompt"] = f"SELECT * FROM {table} LIMIT 10"
            st.toast(f"Queued preview: {table}", icon="🔍")


def render_schema_drawer(store: ConversationStore) -> None:
    """Render the slide-over schema drawer if toggled on.

    Intended to be invoked from the orchestrator. The drawer mounts inside
    ``st.sidebar`` so users can collapse it by closing the sidebar.
    """
    if not st.session_state.get("show_schema_drawer"):
        return

    with st.sidebar:
        st.markdown("### 🗄️ Schema Explorer")
        conn_name = st.session_state.get("active_connection", "_local")
        schema, source = _resolve_schema(conn_name, store)
        st.caption(f"Active: `{conn_name}` · source: `{source}`")

        if st.button("↻ Refresh schema", key="schema_refresh_btn", width="stretch"):
            _cache_set(conn_name, None)
            st.rerun()

        if not schema:
            st.info("No tables found for this connection.")
            return

        for entry in schema:
            _render_entry(entry)
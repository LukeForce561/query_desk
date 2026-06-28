from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from query_desk.db import ConversationStore
from query_desk.models import Connection, LLMProviderConfig
from query_desk.tools.connection_manager import ConnectionManager
from query_desk.tools.schema_discovery import discover_schema


def render_sidebar(store: ConversationStore) -> LLMProviderConfig:
    with st.sidebar:
        st.markdown(
            """<div class="sidebar-brand">◈ <span>QueryDesk</span></div>""",
            unsafe_allow_html=True,
        )

        llm_config = _render_llm_settings()
        _render_conversations(store)
        _render_connections(store)

    return llm_config


def _render_llm_settings() -> LLMProviderConfig:
    st.markdown('<div class="sidebar-section">AI Model</div>', unsafe_allow_html=True)

    provider_type = st.radio(
        "Provider",
        options=["ollama", "remote"],
        format_func=lambda x: "🦙 Ollama (Local)" if x == "ollama" else "☁️ Remote API",
        key="provider_type",
        label_visibility="collapsed",
    )

    config = LLMProviderConfig()

    if provider_type == "ollama":
        config.provider_type = "ollama"
        models = _get_ollama_models()
        config.model = st.selectbox("Model", models, key="ollama_model")
        if st.button("🔄 Refresh Models", use_container_width=True, key="refresh_models"):
            st.rerun()
    else:
        provider_presets = {
            "OpenAI": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o"},
            "Anthropic": {"base_url": "https://api.anthropic.com/v1", "model": "claude-sonnet-4-20250514"},
            "Groq": {"base_url": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile"},
            "Together": {"base_url": "https://api.together.xyz/v1", "model": "mistralai/Mixtral-8x22B-Instruct-v0.1"},
            "DeepSeek": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
            "OpenRouter": {"base_url": "https://openrouter.ai/api/v1", "model": "anthropic/claude-3.5-sonnet"},
            "Gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "model": "gemini-2.0-flash"},
            "Custom": {"base_url": "", "model": ""},
        }
        preset = st.selectbox("Provider Preset", list(provider_presets.keys()), key="provider_preset")
        preset_config = provider_presets[preset]

        config.base_url = st.text_input("Base URL", value=preset_config["base_url"] or "", key="llm_base_url", placeholder="https://api.openai.com/v1")
        config.api_key = st.text_input("API Key", type="password", key="llm_api_key", placeholder="sk-...")
        config.model = st.text_input("Model Name", value=preset_config["model"] or "", key="llm_model", placeholder="gpt-4o")

        if preset == "Anthropic":
            config.provider_type = "anthropic"
        else:
            config.provider_type = "openai_compatible"

        test_disabled = not (config.api_key and config.model)
        if st.button("🔗 Test Connection", use_container_width=True, key="test_llm", disabled=test_disabled):
            _test_llm_connection(config)

    config.temperature = st.slider("Temperature", 0.0, 2.0, 0.3, 0.1, key="llm_temp")
    config.max_tokens = st.slider("Max Tokens", 256, 32768, 4096, 256, key="llm_max_tokens")

    st.divider()
    return config


def _get_ollama_models() -> list[str]:
    try:
        import ollama
        resp = ollama.Client().list()
        return [m.model for m in getattr(resp, "models", [])]
    except Exception:
        return []


def _pii_columns(df) -> list[str]:
    try:
        from query_desk.data.suggestions import has_pii
        return has_pii([{"name": c} for c in df.columns])
    except Exception:
        return []


def _test_llm_connection(config: LLMProviderConfig):
    import asyncio
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    if config.provider_type == "ollama":
        from query_desk.llm.ollama_provider import OllamaProvider
        provider = OllamaProvider(model=config.model)
    elif config.provider_type == "anthropic":
        from query_desk.llm.openai_compatible import AnthropicProvider
        provider = AnthropicProvider(model=config.model, api_key=config.api_key or "")
    else:
        from query_desk.llm.openai_compatible import OpenAICompatibleProvider
        provider = OpenAICompatibleProvider(
            model=config.model, api_key=config.api_key or "", base_url=config.base_url or ""
        )

    try:
        gen = provider.stream_chat(
            [{"role": "user", "content": "Say exactly: connected"}],
            temperature=0.1,
            max_tokens=10,
        )
        result = ""
        while True:
            try:
                chunk = loop.run_until_complete(gen.__anext__())
                result += chunk
            except StopAsyncIteration:
                break
        result = result.strip()
        if not result:
            st.toast("⚠️ Empty response from provider", icon="⚠️")
        elif result.startswith("Error:"):
            st.toast(f"❌ {result[:80]}", icon="❌")
        else:
            st.toast(f"✅ Connected! Response: {result[:80]}", icon="✅")
    except Exception as e:
        st.toast(f"❌ Connection failed: {e}", icon="❌")


def _render_conversations(store: ConversationStore):
    st.markdown('<div class="sidebar-section">Conversations</div>', unsafe_allow_html=True)

    col1, col2 = st.columns([3, 1])
    with col1:
        if st.button("+ New", use_container_width=True, key="new_conv_btn"):
            conv = store.create_conversation()
            st.session_state.current_conversation_id = conv.id
            st.rerun()
    with col2:
        if st.button("🗑️", use_container_width=True, key="del_conv_btn"):
            cid = st.session_state.get("current_conversation_id")
            if cid:
                store.delete_conversation(cid)
                convs = store.list_conversations()
                if convs:
                    st.session_state.current_conversation_id = convs[0].id
                else:
                    conv = store.create_conversation()
                    st.session_state.current_conversation_id = conv.id
                st.rerun()

    convs = store.list_conversations()
    for conv in convs[:20]:
        title = conv.title
        if len(title) > 35:
            title = title[:35] + "…"
        is_active = conv.id == st.session_state.get("current_conversation_id")
        if st.button(
            title,
            key=f"conv_{conv.id}",
            use_container_width=True,
            type="primary" if is_active else "secondary",
        ):
            st.session_state.current_conversation_id = conv.id
            st.rerun()

    st.divider()


def _render_connections(store: ConversationStore):
    st.markdown('<div class="sidebar-section">Connections</div>', unsafe_allow_html=True)

    with st.expander("📤 Quick Upload (CSV/Parquet)", expanded=False):
        st.caption("Drop a file to load into the local DuckDB engine.")
        quick_file = st.file_uploader(
            "File",
            type=["csv", "parquet", "pq"],
            key="quick_upload",
            label_visibility="collapsed",
        )
        if quick_file is not None:
            try:
                if quick_file.name.endswith(".csv"):
                    df = pd.read_csv(quick_file)
                else:
                    df = pd.read_parquet(quick_file)
                tname = re.sub(r"[^a-zA-Z0-9_]", "", Path(quick_file.name).stem) or "uploaded"
                engine = st.session_state.sql_executor._engines.get("_local")
                if engine:
                    df.to_sql(tname, engine, if_exists="replace", index=False)
                    cid = st.session_state.current_conversation_id
                    from query_desk.app import _set_last, _refresh_local_schema
                    _set_last(df, f"SELECT * FROM {tname}", cid)
                    _refresh_local_schema()
                    pii = _pii_columns(df)
                    pii_warn = ""
                    if pii:
                        pii_warn = f"\n\n⚠️ **PII detected:** {', '.join(f'`{c}`' for c in pii)}"
                    st.success(f"✅ Loaded → `{tname}` ({len(df):,} rows){pii_warn}")
                    st.session_state["pending_prompt"] = f"Show me a summary of {tname}"
                    st.rerun()
            except Exception as e:
                st.error(f"Failed: {e}")

    with st.expander("➕ Add Database Connection", expanded=False):
        conn_name = st.text_input("Connection Name", key="conn_name", placeholder="e.g. production, analytics")
        dialect = st.selectbox(
            "Database Type",
            ["postgresql", "mysql", "sqlite", "duckdb", "bigquery", "snowflake", "mssql"],
            key="conn_dialect",
            help="Select your database type for the connection string format",
        )
        conn_str = st.text_area(
            "Connection String",
            key="conn_string",
            placeholder="postgresql://user:pass@host:5432/dbname",
            help="Examples:\n- PostgreSQL: postgresql://user:pass@localhost:5432/db\n- SQLite: sqlite:///path/to/db.sqlite\n- DuckDB: duckdb:///path/to/db.duckdb\n- MySQL: mysql+pymysql://user:pass@localhost:3306/db",
            height=60,
        )

        discover = st.checkbox("Auto-discover schema", value=True, key="conn_discover")

        if st.button("🔌 Connect", key="conn_save", use_container_width=True):
            _register_connection(store, conn_name, dialect, conn_str, discover)

    conns = store.list_connections()
    for c in conns:
        if c.name == "_local":
            continue
        status = "🟢" if c.is_active else "🔴"
        col1, col2, col3 = st.columns([3, 1, 1])
        with col1:
            st.markdown(f"{status} **{c.name}**  \n`{c.dialect}`")
        with col2:
            if st.button("🔄", key=f"refresh_conn_{c.id}", help="Refresh schema"):
                _refresh_connection(store, c)
                st.rerun()
        with col3:
            if st.button("✕", key=f"del_conn_{c.id}", help="Remove connection"):
                _remove_connection(store, c)
                st.rerun()

    st.divider()


def _register_connection(store: ConversationStore, name: str, dialect: str, conn_str: str, discover: bool = True):
    if not name or not conn_str:
        st.error("Name and connection string are required")
        return

    from query_desk.tools.connection_manager import ConnectionManager
    mgr = ConnectionManager()
    normalized = ConnectionManager.normalize_url(conn_str, dialect)
    success, msg = mgr.test_connection(normalized, dialect)
    if not success:
        st.error(f"Connection failed: {msg}")
        return

    schema_data = None
    if discover:
        with st.spinner("Discovering schema..."):
            schema_data = discover_schema(normalized, dialect)
            if schema_data and "error" not in schema_data[0]:
                st.toast(f"Found {len(schema_data)} tables", icon="📋")

    conn = Connection(
        id=str(uuid.uuid4()),
        name=name,
        dialect=dialect,
        connection_string=conn_str,
        is_active=True,
        schema_snapshot=schema_data,
    )
    store.add_connection(conn)

    if "sql_executor" in st.session_state:
        st.session_state.sql_executor.register_engine(name, normalized, dialect)

    st.success(f"✅ Connected to {name}")
    st.rerun()


def _remove_connection(store: ConversationStore, conn: Connection):
    store.delete_connection(conn.name)
    if "sql_executor" in st.session_state:
        st.session_state.sql_executor._engines.pop(conn.name, None)


def _refresh_connection(store: ConversationStore, conn: Connection):
    try:
        normalized = ConnectionManager.normalize_url(conn.connection_string, conn.dialect)
        schema_data = discover_schema(normalized, conn.dialect)
        if schema_data and "error" not in schema_data[0]:
            conn.schema_snapshot = schema_data
            store.add_connection(conn)
            st.toast(f"Refreshed {conn.name}: {len(schema_data)} tables", icon="✅")
        else:
            st.toast(f"Could not refresh {conn.name}", icon="⚠️")
    except Exception as e:
        st.toast(f"Refresh failed: {e}", icon="❌")


def render_jobs_panel(store: ConversationStore):
    st.markdown('<div class="sidebar-section">Scheduled Jobs</div>', unsafe_allow_html=True)

    if "job_manager" not in st.session_state or st.session_state.job_manager is None:
        st.caption("Scheduler unavailable")
        st.divider()
        return

    jm = st.session_state.job_manager
    jobs = jm.get_jobs()

    if not jobs:
        st.caption("No scheduled jobs")

    for job in jobs[:10]:
        with st.container():
            st.markdown(f"**{job['name']}**  \n⏰ {job.get('next_run', '?')}")
            col1, col2, col3 = st.columns([1, 1, 1])
            with col1:
                if st.button("▶️ Run", key=f"run_{job['id']}", use_container_width=True):
                    jm.run_job_now(job["id"])
                    st.toast(f"Running {job['name']}")
            with col2:
                if st.button("⏸️", key=f"pause_{job['id']}", use_container_width=True):
                    jm.pause_job(job["id"])
                    st.rerun()
            with col3:
                if st.button("✕", key=f"del_job_{job['id']}", use_container_width=True):
                    jm.remove_job(job["id"])
                    store.delete_job_config(job["id"])
                    st.rerun()

    st.divider()

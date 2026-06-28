from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from query_desk.db import ConversationStore
from query_desk.models import Connection, LLMModel, LLMProviderConfig
from query_desk.tools.connection_manager import ConnectionManager
from query_desk.tools.schema_discovery import discover_schema


_PROVIDER_PRESETS = {
    "Ollama (local)": {"base_url": "", "model": "", "provider_type": "ollama"},
    "OpenAI": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o", "provider_type": "openai_compatible"},
    "Anthropic": {"base_url": "https://api.anthropic.com/v1", "model": "claude-sonnet-4-20250514", "provider_type": "anthropic"},
    "Groq": {"base_url": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile", "provider_type": "openai_compatible"},
    "Together": {"base_url": "https://api.together.xyz/v1", "model": "mistralai/Mixtral-8x22B-Instruct-v0.1", "provider_type": "openai_compatible"},
    "DeepSeek": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "provider_type": "openai_compatible"},
    "OpenRouter": {"base_url": "https://openrouter.ai/api/v1", "model": "anthropic/claude-3.5-sonnet", "provider_type": "openai_compatible"},
    "Gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "model": "gemini-2.0-flash", "provider_type": "openai_compatible"},
    "Custom": {"base_url": "", "model": "", "provider_type": "openai_compatible"},
}


def render_sidebar(store: ConversationStore) -> LLMModel | None:
    with st.sidebar:
        st.markdown(
            """<div class="sidebar-brand">◈ <span>QueryDesk</span></div>""",
            unsafe_allow_html=True,
        )

        active_model = _render_llm_settings(store)
        _render_conversations(store)
        _render_connections(store)

    return active_model


def _render_llm_settings(store: ConversationStore) -> LLMModel | None:
    st.markdown('<div class="sidebar-section">AI Model</div>', unsafe_allow_html=True)

    models = store.list_llm_models()
    active = next((m for m in models if m.is_active), None)

    if models:
        _render_model_list(store, models, active)
    else:
        st.caption("No models configured yet — add one below ↓")
        ollama_models = _get_ollama_models()
        if ollama_models:
            if st.button(f"➕ Add local Ollama model ({ollama_models[0]})", use_container_width=True, key="auto_add_ollama"):
                new = LLMModel(
                    name=f"Local: {ollama_models[0]}",
                    provider_type="ollama",
                    model=ollama_models[0],
                )
                store.add_llm_model(new)
                store.set_active_llm_model(new.id)
                st.toast(f"✅ Added {new.name}", icon="➕")
                st.rerun()

    with st.expander("➕ Add / Edit Model", expanded=not models):
        _render_model_form(store, editing=st.session_state.pop("edit_model", None))

    active = store.get_active_llm_model()
    if active:
        st.caption(f"Active: **{active.name}** ({active.provider_type})")
    else:
        st.caption("No active model — add one above ↑")

    st.divider()
    return active


def _render_model_list(store: ConversationStore, models: list[LLMModel], active: LLMModel | None):
    for m in models:
        is_active = active is not None and m.id == active.id
        cols = st.columns([5, 1, 1, 1])
        with cols[0]:
            badge = "🟢" if is_active else "⚪"
            label = f"{badge} **{m.name}**  \n`{m.provider_type}` · {m.model or '(no model)'}"
            if st.button(label, key=f"sel_model_{m.id}", use_container_width=True, type="primary" if is_active else "secondary"):
                store.set_active_llm_model(m.id)
                st.toast(f"✅ Active model: {m.name}", icon="🟢")
                st.rerun()
        with cols[1]:
            if st.button("✏️", key=f"edit_model_btn_{m.id}", help="Edit"):
                st.session_state["edit_model"] = m
                st.rerun()
        with cols[2]:
            test_label = "🔗"
            if st.button(test_label, key=f"test_model_{m.id}", help="Test connection"):
                _test_llm_connection(m)
        with cols[3]:
            if st.button("🗑️", key=f"del_model_{m.id}", help="Delete"):
                store.delete_llm_model(m.id)
                st.toast(f"Removed {m.name}", icon="🗑️")
                st.rerun()


def _render_model_form(store: ConversationStore, editing: LLMModel | None = None):
    preset_names = list(_PROVIDER_PRESETS.keys())
    if editing is None:
        st.markdown("**Add a new model**")
        editing = LLMModel(
            name="",
            provider_type="openai_compatible",
            model="",
            base_url="",
        )
        is_edit = False
    else:
        st.markdown(f"**Edit: {editing.name}**")
        is_edit = True

    name = st.text_input(
        "Display name",
        value=editing.name,
        key=f"model_name_{editing.id}",
        placeholder="e.g. Claude Sonnet (prod)",
    )

    current_provider = editing.provider_type
    if current_provider == "ollama":
        default_idx = 0
    else:
        for i, p in enumerate(preset_names):
            if _PROVIDER_PRESETS[p]["provider_type"] == current_provider and _PROVIDER_PRESETS[p]["model"] == editing.model:
                default_idx = i
                break
        else:
            default_idx = preset_names.index("Custom")

    preset = st.selectbox(
        "Preset",
        preset_names,
        index=default_idx,
        key=f"model_preset_{editing.id}",
    )
    preset_cfg = _PROVIDER_PRESETS[preset]

    if preset == "Custom":
        base_url = st.text_input(
            "Base URL",
            value=editing.base_url or "",
            key=f"model_base_{editing.id}",
            placeholder="https://api.example.com/v1",
        )
        model_name = st.text_input(
            "Model name",
            value=editing.model or "",
            key=f"model_model_{editing.id}",
            placeholder="gpt-4o, claude-3-5-sonnet, …",
        )
    elif preset == "Ollama (local)":
        base_url = ""
        local_models = _get_ollama_models()
        if local_models:
            cur_idx = local_models.index(editing.model) if editing.model in local_models else 0
            model_name = st.selectbox("Model", local_models, index=cur_idx, key=f"model_model_{editing.id}")
        else:
            st.warning("No Ollama models detected. Run `ollama pull llama3.2` first.")
            model_name = st.text_input(
                "Model name",
                value=editing.model or "",
                key=f"model_model_{editing.id}",
                placeholder="llama3.2",
            )
    else:
        base_url = st.text_input(
            "Base URL",
            value=editing.base_url or preset_cfg["base_url"],
            key=f"model_base_{editing.id}",
        )
        model_name = st.text_input(
            "Model name",
            value=editing.model or preset_cfg["model"],
            key=f"model_model_{editing.id}",
        )

    if preset == "Ollama (local)":
        provider_type = "ollama"
    else:
        provider_type = preset_cfg["provider_type"]

    if provider_type != "ollama":
        existing_key = editing.api_key or ""
        masked = "•" * min(len(existing_key), 16) if existing_key else ""
        show_key = st.checkbox("Show API key", value=False, key=f"model_showkey_{editing.id}")
        new_key = st.text_input(
            "API key",
            value=(existing_key if show_key else masked),
            type="default" if show_key else "password",
            key=f"model_key_{editing.id}",
            placeholder="sk-…",
            help="Stored locally only (DuckDB at ~/.querydesk/store.duckdb).",
        )
        if not show_key and masked and new_key == masked:
            api_key = existing_key
        else:
            api_key = new_key
    else:
        api_key = None

    temp_col, tok_col = st.columns(2)
    with temp_col:
        temperature = st.slider("Temp", 0.0, 2.0, editing.temperature, 0.1, key=f"model_temp_{editing.id}")
    with tok_col:
        max_tokens = st.slider("Max tok", 256, 32768, editing.max_tokens, 256, key=f"model_tok_{editing.id}")

    btn_cols = st.columns([1, 1, 2])
    with btn_cols[0]:
        if st.button("💾 Save" if is_edit else "➕ Add", use_container_width=True, key=f"save_model_{editing.id}"):
            if not name.strip():
                st.error("Display name is required")
            elif not model_name.strip():
                st.error("Model name is required")
            elif provider_type != "ollama" and not (api_key or "").strip():
                st.error("API key is required for this provider")
            else:
                new = LLMModel(
                    id=editing.id if is_edit else str(uuid.uuid4()),
                    name=name.strip(),
                    provider_type=provider_type,
                    api_key=api_key if provider_type != "ollama" else None,
                    base_url=base_url if provider_type != "ollama" else None,
                    model=model_name.strip(),
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                if is_edit:
                    store.update_llm_model(new)
                    st.toast(f"✅ Updated {new.name}", icon="💾")
                else:
                    store.add_llm_model(new)
                    if not store.get_active_llm_model():
                        store.set_active_llm_model(new.id)
                    st.toast(f"✅ Added {new.name}", icon="➕")
                if "edit_model" in st.session_state:
                    del st.session_state["edit_model"]
                st.rerun()
    with btn_cols[1]:
        if is_edit and st.button("✕ Cancel", use_container_width=True, key=f"cancel_edit_{editing.id}"):
            if "edit_model" in st.session_state:
                del st.session_state["edit_model"]
            st.rerun()
    with btn_cols[2]:
        if is_edit:
            st.caption("Edits apply to next request.")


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


def _test_llm_connection(config: LLMProviderConfig | LLMModel):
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

    _render_local_tables(store)

    with st.expander("📤 Quick Upload (CSV/Parquet)", expanded=False):
        st.caption("Drop a file to load into the local DuckDB engine. Data persists across restarts.")
        quick_file = st.file_uploader(
            "File",
            type=["csv", "parquet", "pq"],
            key="quick_upload",
            label_visibility="collapsed",
        )
        if quick_file is not None:
            _handle_quick_upload(store, quick_file)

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


def _render_local_tables(store: ConversationStore):
    """Show all tables currently in the local DuckDB."""
    conns = store.list_connections()
    duck = next((c for c in conns if c.name == "_local"), None)
    if not duck or not duck.schema_snapshot:
        st.caption("_local: (empty)")
        return
    tables = [s for s in duck.schema_snapshot if "table" in s and "error" not in s]
    if not tables:
        st.caption("_local: (empty)")
        return
    st.caption(f"_local: **{len(tables)}** table(s)")
    for s in tables[:8]:
        cols = ", ".join(c.get("name", "?") for c in s.get("columns", []))[:50]
        st.markdown(
            f"<div style='font-size:11px;color:#94a3b8;margin:2px 0;'>"
            f"📊 <b>{s['table']}</b> · {s.get('row_count', 0):,} rows<br>"
            f"<span style='color:#475569;'>{cols}{'…' if len(cols) == 50 else ''}</span></div>",
            unsafe_allow_html=True,
        )
    if len(tables) > 8:
        st.caption(f"+ {len(tables) - 8} more")

    if st.button("🗑️ Drop _local tables", key="drop_local_btn", use_container_width=True):
        engine = st.session_state.sql_executor._engines.get("_local")
        if engine:
            from sqlalchemy import text as _text
            with engine.connect() as conn:
                for s in tables:
                    try:
                        conn.execute(_text(f'DROP TABLE IF EXISTS "{s["table"]}"'))
                        conn.commit()
                    except Exception:
                        pass
            from query_desk.app import _refresh_local_schema
            _refresh_local_schema()
            st.toast("Cleared _local tables", icon="🗑️")
            st.rerun()


def _handle_quick_upload(store: ConversationStore, quick_file):
    try:
        if quick_file.name.endswith(".csv"):
            df = pd.read_csv(quick_file)
        else:
            df = pd.read_parquet(quick_file)
        tname = re.sub(r"[^a-zA-Z0-9_]", "", Path(quick_file.name).stem) or "uploaded"
        conns = store.list_connections()
        existing = set()
        for c in conns:
            if c.schema_snapshot:
                existing.update(s.get("table") for s in c.schema_snapshot if "table" in s)
        if tname in existing:
            tname = f"{tname}_{uuid.uuid4().hex[:4]}"

        engine = st.session_state.sql_executor._engines.get("_local")
        if not engine:
            st.error("Local engine not initialized")
            return

        df.to_sql(tname, engine, if_exists="replace", index=False)
        cid = st.session_state.current_conversation_id
        from query_desk.app import _set_last, _refresh_local_schema
        _set_last(df, f"SELECT * FROM {tname}", cid)
        _refresh_local_schema()

        pii = _pii_columns(df)
        pii_warn = ""
        if pii:
            pii_warn = f"\n\n⚠️ **PII detected:** {', '.join(f'`{c}`' for c in pii)}"
        st.success(f"✅ Loaded → `{tname}` ({len(df):,} rows × {len(df.columns)} cols){pii_warn}")
        st.session_state["pending_prompt"] = f"Show me a summary of {tname}"
        st.rerun()
    except Exception as e:
        st.error(f"Failed to load file: {e}")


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

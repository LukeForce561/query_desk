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
        _render_recent_files()
        render_jobs_panel(store)
        _render_shortcuts()

    return active_model


def _render_llm_settings(store: ConversationStore) -> LLMModel | None:
    """Two-section LLM UI: Local (Ollama) primary, Cloud secondary."""
    st.markdown('<div class="sidebar-section">AI Model</div>', unsafe_allow_html=True)

    active = store.get_active_llm_model()
    if active:
        st.markdown(
            f"<div style='background:#1e293b;border:1px solid #6366f1;border-radius:8px;"
            f"padding:6px 10px;margin-bottom:8px;font-size:12px;'>"
            f"<span style='color:#10b981;'>●</span> <b>{active.name}</b><br>"
            f"<span style='color:#94a3b8;font-size:11px;'>{active.provider_type} · {active.model or '(no model)'}</span>"
            f"</div>",
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            "<div style='background:#1e293b;border:1px solid #334155;border-radius:8px;"
            "padding:6px 10px;margin-bottom:8px;font-size:12px;color:#94a3b8;'>"
            "⚪ No active model — pick one below"
            "</div>",
            unsafe_allow_html=True,
        )

    editing = st.session_state.pop("edit_model", None)
    _render_ollama_section(store, active, editing)
    _render_cloud_section(store, active, editing)

    st.divider()
    return active


def _render_ollama_section(store: ConversationStore, active: LLMModel | None, editing: LLMModel | None = None):
    """Ollama is the local-first path — show it prominently."""
    with st.expander("🦙 Local (Ollama)", expanded=True):
        if editing and editing.provider_type == "ollama":
            st.markdown(f"**Editing: {editing.name}**")
            with st.form(f"ollama_edit_form_{editing.id}"):
                new_name = st.text_input("Display name", value=editing.name, key=f"ollama_edit_name_{editing.id}")
                local_models = _get_ollama_models()
                if local_models and editing.model in local_models:
                    cur_idx = local_models.index(editing.model)
                    new_model = st.selectbox("Model", local_models, index=cur_idx, key=f"ollama_edit_model_{editing.id}")
                else:
                    new_model = st.text_input("Model", value=editing.model or "", key=f"ollama_edit_model_{editing.id}")
                cols = st.columns(2)
                with cols[0]:
                    new_temp = st.slider("Temp", 0.0, 2.0, editing.temperature, 0.1, key=f"ollama_edit_temp_{editing.id}")
                with cols[1]:
                    new_tok = st.slider("Max tok", 256, 32768, editing.max_tokens, 256, key=f"ollama_edit_tok_{editing.id}")
                btn_cols = st.columns(2)
                with btn_cols[0]:
                    if st.form_submit_button("💾 Save", use_container_width=True):
                        if not new_name.strip() or not new_model.strip():
                            st.error("Name and model are required")
                        else:
                            updated = LLMModel(
                                id=editing.id,
                                name=new_name.strip(),
                                provider_type="ollama",
                                model=new_model.strip(),
                                temperature=new_temp,
                                max_tokens=new_tok,
                            )
                            store.update_llm_model(updated)
                            st.success(f"✅ Updated {updated.name}")
                with btn_cols[1]:
                    if st.form_submit_button("✕ Cancel", use_container_width=True):
                        st.rerun()
            return

        try:
            from query_desk.app import _ollama_models_cached
            cached = _ollama_models_cached()
            if cached is None:
                ollama_running = False
                available = []
            else:
                ollama_running = True
                available = cached
        except Exception:
            ollama_running = False
            available = []

        if not ollama_running:
            st.error("Ollama not running")
            st.caption("Start it with: `ollama serve`")
            with st.form("manual_ollama_form", clear_on_submit=True):
                st.caption("Or enter a model name manually:")
                manual_name = st.text_input("Model", placeholder="llama3.2", key="manual_ollama_model")
                if st.form_submit_button("➕ Add", use_container_width=True):
                    if manual_name.strip():
                        _add_ollama_model(store, manual_name.strip())
                        st.rerun()
            return

        saved = {m.model: m for m in store.list_llm_models() if m.provider_type == "ollama"}
        st.caption(f"✓ Running · {len(available)} model(s) installed")

        if st.button("🔄 Refresh", use_container_width=True, key="ollama_refresh"):
            st.rerun()

        unsaved = [m for m in available if m not in saved]
        if unsaved:
            st.markdown("**Available to add:**")
            for m in unsaved[:8]:
                cols = st.columns([5, 1])
                with cols[0]:
                    st.markdown(f"<div style='font-size:12px;color:#cbd5e1;'>📦 {m}</div>", unsafe_allow_html=True)
                with cols[1]:
                    if st.button("➕", key=f"add_ollama_{m}", help=f"Save {m}"):
                        _add_ollama_model(store, m)
                        st.rerun()
            if len(unsaved) > 8:
                st.caption(f"+ {len(unsaved) - 8} more — refresh to see all")
            if len(unsaved) > 1:
                if st.button(f"➕ Save all {len(unsaved)} models", use_container_width=True, key="save_all_ollama"):
                    for m in unsaved:
                        _add_ollama_model(store, m, toast=False)
                    st.toast(f"✅ Saved {len(unsaved)} Ollama models", icon="➕")
                    st.rerun()

        if saved:
            st.markdown("**Saved:**")
            for m in saved.values():
                _render_model_row(store, m, active)


def _add_ollama_model(store: ConversationStore, model_name: str, toast: bool = True):
    name = f"🦙 {model_name}"
    new = LLMModel(name=name, provider_type="ollama", model=model_name)
    store.add_llm_model(new)
    if not store.get_active_llm_model():
        store.set_active_llm_model(new.id)
    if toast:
        st.toast(f"✅ Added {name}", icon="🦙")


def _render_cloud_section(store: ConversationStore, active: LLMModel | None, editing: LLMModel | None = None):
    """Cloud APIs (OpenAI, Anthropic, etc.) — secondary, with their own form."""
    saved_cloud = [m for m in store.list_llm_models() if m.provider_type != "ollama"]

    with st.expander(f"☁️ Cloud APIs ({len(saved_cloud)})", expanded=bool(saved_cloud) or (editing is not None and editing.provider_type != "ollama")):
        if saved_cloud:
            for m in saved_cloud:
                _render_model_row(store, m, active)

        st.markdown("---")

        if editing and editing.provider_type != "ollama":
            st.markdown(f"**Editing: {editing.name}**")
            with st.form(f"cloud_edit_form_{editing.id}"):
                _render_cloud_form_body(store, editing=editing)
        else:
            st.caption("Add a cloud model:")
            with st.form("cloud_add_form", clear_on_submit=False):
                _render_cloud_form_body(store)


def _render_cloud_form_body(store: ConversationStore, editing: LLMModel | None = None):
    """Shared body for cloud form: preset, URL/key overrides, model, temp/tokens."""
    is_edit = editing is not None
    preset_names = list(_PROVIDER_PRESETS.keys())
    if is_edit:
        for i, p in enumerate(preset_names):
            if _PROVIDER_PRESETS[p]["provider_type"] == editing.provider_type and _PROVIDER_PRESETS[p]["model"] == editing.model:
                default_idx = i
                break
        else:
            default_idx = preset_names.index("Custom")
    else:
        default_idx = 0

    preset = st.selectbox("Provider", preset_names, index=default_idx, key=f"cloud_preset_{editing.id if editing else 'new'}")
    preset_cfg = _PROVIDER_PRESETS[preset]

    base_url = st.text_input(
        "Base URL",
        value=(editing.base_url if editing else "") or preset_cfg["base_url"],
        key=f"cloud_url_{editing.id if editing else 'new'}",
        placeholder="https://api.example.com/v1",
    )

    model_name = st.text_input(
        "Model",
        value=(editing.model if editing else "") or preset_cfg["model"],
        key=f"cloud_model_{editing.id if editing else 'new'}",
        placeholder="gpt-4o, claude-3-5-sonnet, …",
    )

    existing_key = (editing.api_key if editing else "") or ""
    masked = "•" * min(len(existing_key), 16) if existing_key else ""
    show_key = st.checkbox("Show key", value=False, key=f"cloud_showkey_{editing.id if editing else 'new'}")
    api_key = st.text_input(
        "API key",
        value=(existing_key if show_key else masked),
        type="default" if show_key else "password",
        key=f"cloud_key_{editing.id if editing else 'new'}",
        placeholder="sk-…",
        help="Stored locally only (DuckDB at ~/.querydesk/store.duckdb).",
    )
    if not show_key and masked and api_key == masked:
        api_key = existing_key

    cols = st.columns(2)
    with cols[0]:
        temperature = st.slider("Temp", 0.0, 2.0, editing.temperature if editing else 0.3, 0.1, key=f"cloud_temp_{editing.id if editing else 'new'}")
    with cols[1]:
        max_tokens = st.slider("Max tok", 256, 32768, editing.max_tokens if editing else 4096, 256, key=f"cloud_tok_{editing.id if editing else 'new'}")

    btn_cols = st.columns([1, 1])
    with btn_cols[0]:
        if st.form_submit_button("💾 Save" if is_edit else "➕ Add", use_container_width=True):
            display_name = f"{preset}: {model_name}" if not is_edit else (editing.name or f"{preset}: {model_name}")
            if not model_name.strip():
                st.error("Model name is required")
            elif not (api_key or "").strip():
                st.error("API key is required")
            else:
                new = LLMModel(
                    id=editing.id if is_edit else str(uuid.uuid4()),
                    name=display_name.strip(),
                    provider_type=preset_cfg["provider_type"],
                    api_key=api_key,
                    base_url=base_url,
                    model=model_name.strip(),
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                if is_edit:
                    store.update_llm_model(new)
                    st.success(f"✅ Updated {new.name}")
                else:
                    store.add_llm_model(new)
                    if not store.get_active_llm_model():
                        store.set_active_llm_model(new.id)
                    st.success(f"✅ Added {new.name}")
    with btn_cols[1]:
        if is_edit and st.form_submit_button("✕ Cancel", use_container_width=True):
            if "edit_model" in st.session_state:
                del st.session_state["edit_model"]
            st.rerun()


def _render_model_row(store: ConversationStore, m: LLMModel, active: LLMModel | None):
    is_active = active is not None and m.id == active.id
    cols = st.columns([5, 1, 1, 1])
    with cols[0]:
        badge = "🟢" if is_active else "⚪"
        icon = "🦙" if m.provider_type == "ollama" else "☁️"
        if st.button(
            f"{badge} {icon} **{m.name}**",
            key=f"sel_model_{m.id}",
            use_container_width=True,
            type="primary" if is_active else "secondary",
            help=f"{m.provider_type} · {m.model or '(no model)'}",
        ):
            store.set_active_llm_model(m.id)
            st.toast(f"✅ Active: {m.name}", icon="🟢")
            st.rerun()
    with cols[1]:
        if st.button("✏️", key=f"edit_model_btn_{m.id}", help="Edit"):
            st.session_state["edit_model"] = m
            st.rerun()
    with cols[2]:
        if st.button("🔗", key=f"test_model_{m.id}", help="Test"):
            _test_llm_connection(m)
    with cols[3]:
        if st.button("🗑️", key=f"del_model_{m.id}", help="Delete"):
            st.session_state[f"confirm_del_model_{m.id}"] = True
            st.rerun()
    if st.session_state.pop(f"confirm_del_model_{m.id}", False):
        st.warning(f"Remove **{m.name}**?")
        cc1, cc2 = st.columns(2)
        with cc1:
            if st.button("✅ Yes", type="primary", use_container_width=True, key=f"confirm_yes_del_model_{m.id}"):
                store.delete_llm_model(m.id)
                st.toast(f"Removed {m.name}", icon="🗑️")
                st.rerun()
        with cc2:
            if st.button("✕", use_container_width=True, key=f"confirm_no_del_model_{m.id}"):
                st.rerun()


def _get_ollama_models() -> list[str]:
    """Cached list of installed Ollama model names (shared with app.py cache)."""
    try:
        from query_desk.app import _ollama_models_cached
        models = _ollama_models_cached()
        return models if models is not None else []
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
        if st.button("🗑️", use_container_width=True, key="del_conv_btn", help="Delete current conversation"):
            st.session_state["confirm_delete_conv"] = True
            st.rerun()

    if st.session_state.pop("confirm_delete_conv", False):
        cid = st.session_state.get("current_conversation_id")
        if cid:
            conv = store.get_conversation(cid)
            title = conv.title if conv else "?"
            st.warning(f"Delete **{title}**? This cannot be undone.")
            c1, c2 = st.columns(2)
            with c1:
                if st.button("✅ Yes, delete", type="primary", use_container_width=True, key="confirm_yes_del_conv"):
                    store.delete_conversation(cid)
                    convs = store.list_conversations()
                    if convs:
                        st.session_state.current_conversation_id = convs[0].id
                    else:
                        new = store.create_conversation()
                        st.session_state.current_conversation_id = new.id
                    st.session_state["pending_prompt"] = None
                    st.toast(f"Deleted {title}", icon="🗑️")
                    st.rerun()
            with c2:
                if st.button("✕ Cancel", use_container_width=True, key="confirm_no_del_conv"):
                    st.rerun()

    convs = store.list_conversations()
    search_q = st.text_input("🔍 Search", key="conv_search", placeholder="Filter conversations…", label_visibility="collapsed")
    if search_q:
        qs = search_q.lower()
        convs = [c for c in convs if qs in c.title.lower()]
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
    if len(convs) == 20 and not search_q:
        st.caption("Showing 20 — type to search above to see more")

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
        table_count = 0
        if c.schema_snapshot:
            table_count = sum(1 for s in c.schema_snapshot if "table" in s and "error" not in s)
        col1, col2, col3 = st.columns([3, 1, 1])
        with col1:
            st.markdown(f"🔌 **{c.name}**  \n`{c.dialect}` · {table_count} table(s)")
        with col2:
            if st.button("🔄", key=f"refresh_conn_{c.id}", help="Refresh schema"):
                _refresh_connection(store, c)
                st.rerun()
        with col3:
            if st.button("✕", key=f"del_conn_{c.id}", help="Remove connection"):
                st.session_state[f"confirm_del_conn_{c.id}"] = True
                st.rerun()
        if st.session_state.pop(f"confirm_del_conn_{c.id}", False):
            st.warning(f"Remove connection **{c.name}**? Saved queries that target it will fail.")
            cc1, cc2 = st.columns(2)
            with cc1:
                if st.button("✅ Yes", type="primary", use_container_width=True, key=f"confirm_yes_del_conn_{c.id}"):
                    _remove_connection(store, c)
                    st.toast(f"Removed {c.name}", icon="🗑️")
                    st.rerun()
            with cc2:
                if st.button("✕", use_container_width=True, key=f"confirm_no_del_conn_{c.id}"):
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

    if st.button("🗑️ Drop all _local tables", key="drop_local_btn", use_container_width=True):
        st.session_state["confirm_drop_local"] = True
        st.rerun()

    if st.session_state.pop("confirm_drop_local", False):
        st.warning(f"Drop **all {len(tables)}** _local tables? This cannot be undone.")
        cc1, cc2 = st.columns(2)
        with cc1:
            if st.button("✅ Yes, drop all", type="primary", use_container_width=True, key="confirm_yes_drop"):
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
                    st.toast(f"Dropped {len(tables)} tables", icon="🗑️")
                    st.rerun()
        with cc2:
            if st.button("✕ Cancel", use_container_width=True, key="confirm_no_drop"):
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


def _render_recent_files():
    files = st.session_state.get("recent_files", [])
    if not files:
        return
    st.markdown('<div class="sidebar-section">Recent Files</div>', unsafe_allow_html=True)
    for f in files[:5]:
        name = Path(f).name
        st.markdown(f"<div style='font-size:12px;color:#94a3b8;'>📂 {name}</div>", unsafe_allow_html=True)
    st.divider()


def _render_shortcuts():
    st.markdown('<div class="sidebar-section">Commands</div>', unsafe_allow_html=True)
    st.markdown(
        "<div style='font-size:11px;color:#64748b;line-height:1.7;'>"
        "<code>/help</code> — all commands<br>"
        "<code>/load &lt;path&gt;</code> — load CSV<br>"
        "<code>/sql &lt;query&gt;</code> — run SQL<br>"
        "<code>/export</code> — save last results<br>"
        "<code>/new</code> · <code>/clear</code>"
        "</div>",
        unsafe_allow_html=True,
    )
    st.divider()


def render_jobs_panel(store: ConversationStore):
    st.markdown('<div class="sidebar-section">⏰ Scheduled Jobs</div>', unsafe_allow_html=True)

    if "job_manager" not in st.session_state or st.session_state.job_manager is None:
        st.caption("Scheduler unavailable")
        return

    jm = st.session_state.job_manager
    jobs = jm.get_jobs()

    if not jobs:
        st.caption("No scheduled jobs — use `querydesk.job.add(...)` to create one")

    for job in jobs[:5]:
        with st.container():
            st.markdown(f"**{job['name']}**  \n⏰ {job.get('next_run', '?')}")
            col1, col2, col3 = st.columns([1, 1, 1])
            with col1:
                if st.button("▶️", key=f"run_{job['id']}", use_container_width=True):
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

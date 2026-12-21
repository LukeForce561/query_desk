"""Top header resource bar for the canvas-first workspace.

Renders the brand mark, active connection & model selectors, telemetry pills,
and the settings/command-palette triggers. Sits above the existing tabbed
sidebar (hybrid layout) and replaces nothing in the legacy sidebar.

Public surface:
    render_top_header(store) -> None

The header reads session-state defaults set in
``query_desk.app.init_session_state``; it never persists directly.
"""
from __future__ import annotations

import streamlit as st

from query_desk.db import ConversationStore


_SUPERVISED_GLYPH = "🛡️"


def _ensure_defaults() -> None:
    """Idempotent defaults so widgets always have a value to bind to."""
    defaults = {
        "active_connection": "_local",
        "active_model": "Default Ollama",
        "last_turn_telemetry": {"sql_ms": 0, "rows": 0, "cost": 0.0},
        "show_settings_modal": False,
        "show_command_palette": False,
        "show_schema_drawer": False,
        "header_key_nonce": "n0",
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def _build_connection_options(store: ConversationStore) -> list[tuple[str, str]]:
    """Return ``(label, raw_name)`` pairs in display order.

    The ``_local`` connection is always first. Each option carries a small
    indicator showing whether the engine is currently registered in the
    SQLExecutor (🟢 reachable, ⚪ registered-but-unreachable).
    """
    executor = st.session_state.get("sql_executor")
    reachable: set[str] = set(executor._engines.keys()) if executor else set()

    options: list[tuple[str, str]] = []
    options.append(("🟢 _local (DuckDB)", "_local"))
    for c in store.list_connections():
        if c.name == "_local":
            continue
        indicator = "🟢" if c.name in reachable else "⚪"
        options.append((f"{indicator} {c.name} ({c.dialect})", c.name))
    return options


def _build_model_options(store: ConversationStore) -> list[str]:
    models = store.list_llm_models()
    if models:
        return [m.name for m in models]
    return ["Default Ollama"]


def _render_brand() -> None:
    st.markdown(
        '<div class="top-header-bar">'
        '<span class="brand-mark">⚡ QueryDesk</span>'
        '</div>',
        unsafe_allow_html=True,
    )


def _key(name: str) -> str:
    """Build a widget key scoped to the current conversation.

    Streamlit raises ``StreamlitDuplicateElementKey`` if the same key is
    registered twice within a single render pass. The orchestrator may
    execute the script multiple times per session (reconnect, rerun), so
    we suffix every header key with the active conversation id AND a
    per-script-run nonce that the orchestrator refreshes on every call.
    """
    conv_id = st.session_state.get("current_conversation_id", "_default")
    nonce = st.session_state.get("header_key_nonce", "n0")
    return f"header::{conv_id}::{nonce}::{name}"


def _render_selectors(store: ConversationStore) -> None:
    conn_options = _build_connection_options(store)
    conn_labels = [label for label, _ in conn_options]
    conn_names = [name for _, name in conn_options]

    model_options = _build_model_options(store)
    active_llm = store.get_active_llm_model()

    cols = st.columns([2, 2, 3, 1])
    with cols[0]:
        st.markdown("#### ⚡ QueryDesk")
    with cols[1]:
        current_label = None
        current_name = st.session_state.active_connection
        for label, name in conn_options:
            if name == current_name:
                current_label = label
                break
        if current_label is None:
            current_label = conn_labels[0]
        # Auto-generated key (Streamlit derives from widget position +
        # container path). Avoids StreamlitDuplicateElementKey when the
        # script reruns against the same session_state.
        selected_label = st.selectbox(
            "Connection",
            conn_labels,
            index=conn_labels.index(current_label),
            label_visibility="collapsed",
        )
        new_name = conn_names[conn_labels.index(selected_label)]
        if new_name != st.session_state.active_connection:
            st.session_state.active_connection = new_name
            st.toast(f"Active connection: {new_name}", icon="🔌")
    with cols[2]:
        current_model = (
            active_llm.name if active_llm and active_llm.name in model_options else model_options[0]
        )
        selected_model = st.selectbox(
            "Model",
            model_options,
            index=model_options.index(current_model),
            label_visibility="collapsed",
        )
        if selected_model != st.session_state.active_model:
            st.session_state.active_model = selected_model
            # Sync with the persisted active model record when possible.
            # Wrap in try/except because concurrent reruns can race on the
            # DuckDB write lock and raise ``TransactionException``; the
            # session-state sync above is enough to keep the UI consistent
            # even if the persisted active-id update fails.
            try:
                match = next((m for m in store.list_llm_models() if m.name == selected_model), None)
                if match:
                    store.set_active_llm_model(match.id)
            except Exception:
                pass
    with cols[3]:
        c1, c2 = st.columns(2)
        with c1:
            if st.button("⚙️", help="Settings (Tools tab)"):
                st.session_state.show_settings_modal = True
                st.rerun()
        with c2:
            if st.button("⌘K", help="Command palette"):
                st.session_state.show_command_palette = True
                st.rerun()


def _render_telemetry() -> None:
    telem = st.session_state.last_turn_telemetry
    st.markdown(
        f"""<div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap;">
            <span class="header-pill"><span class="label">⚡ SQL</span>{telem['sql_ms']}ms</span>
            <span class="header-pill"><span class="label">📊 Rows</span>{telem['rows']:,}</span>
            <span class="header-pill"><span class="label">💵 Cost</span>${telem['cost']:.4f}</span>
        </div>""",
        unsafe_allow_html=True,
    )


def render_top_header(store: ConversationStore) -> None:
    """Render the canvas-first top header bar.

    The function is safe to call multiple times per render pass; it only
    writes back to ``st.session_state`` when the user changes a selector.
    """
    _ensure_defaults()
    _render_brand()
    selector_cols, telem_col = st.columns([9, 3])
    with selector_cols:
        _render_selectors(store)
    with telem_col:
        _render_telemetry()
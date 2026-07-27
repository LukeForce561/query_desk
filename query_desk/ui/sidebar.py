from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from query_desk.db import ConversationStore
from query_desk.models import Connection, LLMModel, LLMProviderConfig, PlatformConnection
from query_desk.scheduler.job_manager import _PRESET_NAMES, _SCHEDULE_PRESETS
from query_desk.tools.connection_manager import ConnectionManager
from query_desk.tools.schema_discovery import discover_schema
from query_desk.ui.buttons import danger, form_primary, form_secondary, primary, secondary
from query_desk.ui.buttons import icon as icon_button
from query_desk.ui.timefmt import humanize_relative
from query_desk.ui.widgets import action_drawer, bulk_toolbar

_UNDO_WINDOW_S = 5


def _schedule_undo(key: str, label: str) -> None:
    """Register a 5-second undo pill. Subsequent renders show a 'Restore' button
    until the deadline expires. Non-blocking, no threads needed.
    """
    st.session_state[f"_undo_{key}"] = {
        "label": label,
        "expires_at": time.time() + _UNDO_WINDOW_S,
    }
    # Track active undo keys explicitly so the renderer doesn't have to
    # scan every session_state key (which is brittle + slow).
    active = st.session_state.setdefault("_undo_active_keys", [])
    if key not in active:
        active.append(key)


def _render_undo_pill(key: str) -> None:
    """If an undo is still active and unhandled, render a 'Restore' button."""
    entry = st.session_state.get(f"_undo_{key}")
    if not entry:
        return
    if time.time() > entry["expires_at"]:
        st.session_state.pop(f"_undo_{key}", None)
        active = st.session_state.get("_undo_active_keys") or []
        if key in active:
            active.remove(key)
        return
    cols = st.columns([4, 1])
    with cols[0]:
        st.caption(f"Undo available for {entry['label']} ({_UNDO_WINDOW_S}s window)")
    with cols[1]:
        if secondary("↶ Restore", key=f"_undo_btn_{key}"):
            data = st.session_state.pop(f"_undo_data_{key}", None)
            st.session_state.pop(f"_undo_{key}", None)
            active = st.session_state.get("_undo_active_keys") or []
            if key in active:
                active.remove(key)
            store = st.session_state.get("store")
            try:
                _execute_undo(store, key, data)
                st.toast("Restored.", icon="✅")
            except Exception as exc:
                st.toast(f"Restore failed: {exc}", icon="⚠️")
            st.rerun()


# ── Unified resource row widgets (P2 #10) ──────────────────────────────────
#
# Every Data-tab item — Database connection, Platform connection, recent file,
# local table — follows the same row shape:
#
#   ┌──────────────────────────────────────┬─────────┬─────┐
#   │ 🔌 <name>                            │ [act]   │ 🗑  │
#   │    <dialect / kind> · <extra>        │         │     │
#   └──────────────────────────────────────┴─────────┴─────┘
#
# `_resource_row` renders the row and the optional action/remove buttons.
# `_confirm_remove` renders the "are you sure?" expansion in a uniform
# style. Keeping these central means connection / platform / file panels
# look identical and any future change (e.g. icon palette) is one edit.


def _resource_row(
    *,
    row_key: str,
    icon_glyph: str,
    primary_label: str,
    secondary_label: str | None = None,
    action_glyph: str | None = None,
    action_tooltip: str | None = None,
    remove_tooltip: str = "Remove",
    layout: tuple[int, int, int] = (6, 2, 1),
):
    """Render a unified resource row. Returns the click event name (or None).

    Args:
        row_key: stable unique key (typically the resource id) used to
            derive widget keys for the action + remove buttons.
        icon_glyph: emoji/icon prefix (e.g. "🔌", "☁️", "📊").
        primary_label: bold first line of the row.
        secondary_label: optional second line in muted color.
        action_glyph: optional glyph for an action button (e.g. "🔄", "🔗").
        action_tooltip: tooltip for the action button.
        remove_tooltip: tooltip for the remove (🗑) button.
        layout: column widths for (label, action, remove).

    Returns one of: None, "action", "remove".
    """
    c1, c2, c3 = st.columns(layout)
    with c1:
        if secondary_label:
            st.markdown(
                f"{icon_glyph} **{primary_label}**  \n"
                f"<span style='font-size:11px;color:var(--text-secondary);'>{secondary_label}</span>",
                unsafe_allow_html=True,
            )
        else:
            st.markdown(f"{icon_glyph} **{primary_label}**")
    result = None
    with c2:
        if action_glyph:
            if icon_button(
                action_glyph,
                key=f"res_act_{row_key}",
                help=action_tooltip or action_glyph,
            ):
                result = "action"
                st.rerun()
    with c3:
        if icon_button("🗑", key=f"res_del_{row_key}", help=remove_tooltip):
            st.session_state[f"_confirm_del_{row_key}"] = True
            st.rerun()
    return result


def _confirm_remove(
    *,
    row_key: str,
    message: str,
    on_confirm,
    confirm_label: str = "🗑 Yes, remove",
    cancel_label: str = "✕ Cancel",
) -> bool:
    """Render the destructive-confirmation block. Returns True if confirmed.

    Two-step UX: row's 🗑 click sets ``_confirm_del_{row_key}`` in
    session state. On the next render we show a warning + confirm/cancel
    pair. Calling ``on_confirm`` performs the actual delete (it should
    raise on failure, which we catch and toast).
    """
    if not st.session_state.pop(f"_confirm_del_{row_key}", False):
        return False
    st.warning(message)
    cc1, cc2 = st.columns(2)
    with cc1:
        if danger(confirm_label, key=f"res_confirm_{row_key}"):
            try:
                on_confirm()
                return True
            except Exception as e:
                st.toast(f"Remove failed: {e}", icon="⚠️")
                return False
    with cc2:
        if secondary(cancel_label, key=f"res_cancel_{row_key}"):
            st.rerun()
    return False


def _render_next_run_preview(job: dict) -> None:
    """Render a tiny inline pill: 'Next: 2026-07-12 02:00 · in 6h 12m' under the job row."""
    from datetime import datetime

    raw = job.get("next_run") or ""
    if not raw or raw == "Paused":
        st.caption("⏸ Paused")
        return
    try:
        dt = datetime.fromisoformat(raw.split(".")[0])
    except Exception:
        return
    delta = dt - datetime.now()
    total_s = int(delta.total_seconds())
    if total_s <= 0:
        pretty = "imminent"
    elif total_s < 60:
        pretty = f"in {total_s}s"
    elif total_s < 3600:
        pretty = f"in {total_s // 60}m"
    elif total_s < 86_400:
        h, m = divmod(total_s // 60, 60)
        pretty = f"in {h}h {m}m"
    else:
        d, h = divmod(total_s // 3600, 24)
        pretty = f"in {d}d {h}h"
    st.caption(f"Next: {dt.strftime('%Y-%m-%d %H:%M')} · {pretty}")


def _execute_undo(store: ConversationStore | None, key: str, data: dict | None) -> None:
    """Best-effort restore for each destructive path."""
    if store is None or data is None:
        return
    if key.startswith("arch_") and data.get("id"):
        store.update_conversation_metadata(data["id"], archived=False)
        st.session_state.current_conversation_id = data["id"]
    elif key.startswith("conv_") and data.get("id") and data.get("title"):
        store.create_conversation(
            title=data["title"],
            model_used=data.get("model_used"),
            fixed_id=data["id"],
        )
        st.session_state.current_conversation_id = data["id"]
    elif key.startswith("conn_") and data.get("id"):
        # Connection delete already detached engine; re-add from snapshot.
        # Snapshot only carries the id; the UI will show 'Re-add manually' if
        # we can't reconstruct the secret, but the keyring entry still exists.
        try:
            from query_desk.db import get_credential
            conn = store.get_connection_by_id(data["id"])
            if conn is None:
                return
            token = get_credential(data["id"])
            if token:
                store.add_connection(conn)
                if "sql_executor" in st.session_state and conn.name:
                    st.session_state.sql_executor.remove_engine(conn.name)
        except Exception:
            return
    elif key.startswith("job_") and data.get("id"):
        job = store.get_job_config(data["id"])
        if job is None:
            return
        store.add_job_config(job)
        jm = st.session_state.get("job_manager")
        if jm is not None:
            try:
                jm.reschedule(job)
            except Exception:
                return




# Platforms supported in Phase 0. New connectors drop into this dict.
_PLATFORM_PRESETS = {
    "salesforce": {
        "label": "Salesforce",
        "needs_instance_url": True,
        "needs_api_version": True,
        "default_api_version": "v60.0",
        "extra_fields": [],
        "help": "Paste a Salesforce access token. Token is stored in OS keyring.",
    },
    "hubspot": {
        "label": "HubSpot",
        "needs_instance_url": False,
        "needs_api_version": False,
        "default_api_version": None,
        "extra_fields": ["portal_id"],
        "help": "Paste a HubSpot private app token (Bearer).",
    },
    "zendesk": {
        "label": "Zendesk",
        "needs_instance_url": False,
        "needs_api_version": False,
        "default_api_version": None,
        "extra_fields": ["subdomain"],
        "help": "Paste Zendesk email + API token (Basic auth).",
    },
    "stripe": {
        "label": "Stripe",
        "needs_instance_url": False,
        "needs_api_version": False,
        "default_api_version": None,
        "extra_fields": [],
        "help": "Paste a Stripe restricted key (rk_... or sk_...).",
    },
}

_PROVIDER_PRESETS = {
    "OpenAI": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o",
        "provider_type": "openai_compatible",
    },
    "Anthropic": {
        "base_url": "https://api.anthropic.com/v1",
        "model": "claude-sonnet-4-20250514",
        "provider_type": "anthropic",
    },
    "Groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "qwen/qwen3-32b",
        "provider_type": "openai_compatible",
    },
    "Together": {
        "base_url": "https://api.together.xyz/v1",
        "model": "mistralai/Mixtral-8x22B-Instruct-v0.1",
        "provider_type": "openai_compatible",
    },
    "DeepSeek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "provider_type": "openai_compatible",
    },
    "OpenRouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "anthropic/claude-3.5-sonnet",
        "provider_type": "openai_compatible",
    },
    "Gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "model": "gemini-2.0-flash",
        "provider_type": "openai_compatible",
    },
    "Custom": {"base_url": "", "model": "", "provider_type": "openai_compatible"},
}

# Curated lists of known-good models per preset. Shown in the cloud form to
# help users pick a valid model without trying random names. The list does
# not need to be exhaustive — the actual server is the source of truth.
_KNOWN_MODELS: dict[str, list[str]] = {
    "OpenAI": ["gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini", "o1", "o1-mini", "o3", "o3-mini"],
    "Groq": [
        "qwen/qwen3-32b",  # Qwen 3 32B (older model, no reasoning params)
        "qwen/qwen3.6-27b",  # Qwen 3.6 27B (reasoning-capable; only accepts reasoning_effort=none|default)
        "openai/gpt-oss-20b",
        "openai/gpt-oss-120b",
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "meta-llama/llama-guard-4-12b",
        "groq/compound",
        "groq/compound-mini",
        "whisper-large-v3-turbo",  # for completeness — Groq also serves audio
    ],
    "Together": [
        "mistralai/Mixtral-8x22B-Instruct-v0.1",
        "meta-llama/Llama-3.3-70B-Instruct-Turbo",
        "Qwen/Qwen2.5-72B-Instruct-Turbo",
        "deepseek-ai/DeepSeek-R1",
    ],
    "DeepSeek": ["deepseek-chat", "deepseek-reasoner"],
    "OpenRouter": [
        "anthropic/claude-3.5-sonnet",
        "openai/gpt-4o",
        "google/gemini-2.0-flash-001",
        "meta-llama/llama-3.3-70b-instruct",
        "qwen/qwen-2.5-72b-instruct",
    ],
    "Gemini": ["gemini-2.0-flash", "gemini-1.5-pro", "gemini-1.5-flash"],
}


def render_sidebar(store: ConversationStore) -> LLMModel | None:
    with st.sidebar:
        st.markdown(
            """<div class="sidebar-brand">◈ <span>QueryDesk</span></div>""",
            unsafe_allow_html=True,
        )

        # The canvas-first view strip (``st.pills`` rendered by the
        # orchestrator above the canvas) replaces the legacy Chat/Dashboard
        # toggle that lived here. Keeping ``_render_nav`` would create a
        # duplicate ``nav_chat`` / ``nav_dashboard`` widget key on every
        # rerun, so it is intentionally omitted in the canvas-first build.
        # ``_render_nav`` remains available for callers who want the legacy
        # behaviour.

        tab_chat, tab_data, tab_tools = st.tabs(["💬 Chat", "📊 Data", "⚙️ Tools"])

        with tab_chat:
            active_model = _render_llm_settings(store)
            _render_conversations(store)
            _render_saved_queries(store)
            _render_command_palette(store)

        with tab_data:
            _render_connections(store)
            _render_platforms(store)
            _render_recent_files()
            _render_chart_gallery(store)

        with tab_tools:
            render_jobs_panel(store)
            _render_plugins_panel()
            _render_audit_log(store)
            _render_shortcuts()
            _render_settings_backup(store)

        # Surface any active undo offers across all sidebar paths.
        active_undo_keys = list(st.session_state.get("_undo_active_keys") or [])
        for undo_key in active_undo_keys:
            if st.session_state.get(f"_undo_{undo_key}") and st.session_state.get(f"_undo_data_{undo_key}"):
                with st.expander(f"↶ Undo panel", expanded=True):
                    _render_undo_pill(undo_key)

    return active_model


def _render_saved_queries(store: ConversationStore):
    with st.expander("⭐ Saved Queries", expanded=False):
        queries = store.list_saved_queries(limit=25)
        if not queries:
            st.caption("Save queries from the Results panel to build a reusable library.")
            return
        for q in queries:
            with st.container():
                cols = st.columns([5, 1])
                with cols[0]:
                    st.markdown(f"**{q['name']}**")
                    st.caption(f"`{q['connection'] or '_local'}` · `{q['sql'][:60]}`")
                    if q.get("tags"):
                        st.caption(f"Tags: {q['tags']}")
                with cols[1]:
                    if icon_button("▶️", key=f"run_sq_{q['id']}", help="Run this saved query"):
                        st.session_state["pending_prompt"] = (
                            f"/sql {q['connection'] or '_local'}: {q['sql']}"
                        )
                        st.rerun()
                    if icon_button("🗑️", key=f"del_sq_{q['id']}", help="Delete saved query"):
                        store.delete_saved_query(q["id"])
                        st.rerun()

        st.divider()

        st.markdown("**Compare two queries**")
        names = {q["name"]: q for q in queries}
        if len(queries) >= 2:
            a = st.selectbox("Baseline", list(names.keys()), key="compare_sel_a")
            b = st.selectbox("Compare with", list(names.keys()), index=1, key="compare_sel_b")
            if a != b and primary("🔍 Compare", key="compare_run_btn"):
                qa, qb = names[a], names[b]
                try:
                    from query_desk.app import _run_saved_query
                    from query_desk.tools.comparison import diff_dataframes, format_diff_summary

                    df_a = _run_saved_query(qa["sql"], qa["connection"] or "_local")
                    df_b = _run_saved_query(qb["sql"], qb["connection"] or "_local")
                    diff = diff_dataframes(df_a, df_b, name_a=a, name_b=b)
                    st.session_state["comparison_result"] = format_diff_summary(diff)
                    st.rerun()
                except Exception as e:
                    st.error(f"Comparison failed: {e}")
        else:
            st.caption("Save at least two queries to compare results.")

        result = st.session_state.pop("comparison_result", None)
        if result:
            st.markdown("---")
            st.markdown(result)


def _render_nav():
    st.markdown('<div class="sidebar-section">View</div>', unsafe_allow_html=True)
    cols = st.columns(2)
    mode = st.session_state.get("view_mode", "chat")
    with cols[0]:
        if st.button(
            "💬 Chat",
            width="stretch",
            type="primary" if mode == "chat" else "secondary",
            key="nav_chat",
        ):
            st.session_state.view_mode = "chat"
            st.rerun()
    with cols[1]:
        if st.button(
            "📊 Dashboard",
            width="stretch",
            type="primary" if mode == "dashboard" else "secondary",
            key="nav_dashboard",
        ):
            st.session_state.view_mode = "dashboard"
            st.rerun()


def _render_command_palette(store: ConversationStore):
    with st.expander("⌨️ Command Palette", expanded=False):
        options = {
            "New conversation": lambda: _cmd_new_conversation(store),
            "Clear current conversation": lambda: _cmd_clear_conversation(store),
            "Toggle dashboard view": lambda: _cmd_toggle_view(),
            "Load sample data": lambda: _cmd_load_samples(),
            "Show help": lambda: _cmd_show_help(),
        }
        choice = st.selectbox(
            "Run command…",
            [""] + list(options.keys()),
            index=0,
            label_visibility="collapsed",
            key="command_palette",
        )
        if choice and choice in options:
            st.session_state["command_palette"] = ""
            options[choice]()
        st.markdown(
            "<div style='font-size:11px;color:var(--text-muted);line-height:1.6;'>"
            "<b>Shortcuts:</b><br>"
            "<code>/new</code> new conv · <code>/clear</code> clear · <code>/sql</code> run SQL<br>"
            "<code>/load &lt;path&gt;</code> · <code>/export</code> · <code>/help</code>"
            "</div>",
            unsafe_allow_html=True,
        )


def _cmd_new_conversation(store: ConversationStore):
    conv = store.create_conversation()
    st.session_state.current_conversation_id = conv.id
    st.session_state.view_mode = "chat"
    st.rerun()


def _cmd_clear_conversation(store: ConversationStore):
    cid = st.session_state.get("current_conversation_id")
    if cid:
        store.delete_messages(cid)
        st.session_state.last_df_by_conv.pop(cid, None)
        st.session_state.last_sql_by_conv.pop(cid, None)
        st.session_state.last_conn_by_conv.pop(cid, None)
        st.toast("Cleared conversation", icon="🧹")
    st.rerun()


def _cmd_toggle_view():
    current = st.session_state.get("view_mode", "chat")
    st.session_state.view_mode = "dashboard" if current == "chat" else "chat"
    st.rerun()


def _cmd_load_samples():
    from query_desk.app import _load_samples

    with st.spinner("Loading samples..."):
        ok = _load_samples(force=False)
    if ok:
        st.toast("✅ Loaded 3 sample datasets", icon="📊")
        st.session_state["pending_prompt"] = "Show me a summary of each sample table"
    else:
        st.warning("Sample tables already exist. Use /load with overwrite if needed.", icon="⚠️")
    st.rerun()


def _cmd_show_help():
    st.session_state["pending_prompt"] = "/help"
    st.rerun()


def _render_chart_gallery(store: ConversationStore):
    with st.expander("📌 Pinned Charts", expanded=False):
        charts = store.list_all_charts(limit=20)
        if not charts:
            st.caption("Pin charts from the Results panel to build a persistent gallery.")
            return
        for ch in charts:
            with st.container():
                cols = st.columns([4, 1])
                with cols[0]:
                    st.markdown(f"**{ch.title or 'Untitled'}**")
                    if ch.source_sql:
                        st.caption(ch.source_sql[:60].replace("\n", " "))
                with cols[1]:
                    if icon_button("🗑️", key=f"del_chart_{ch.id}", help="Delete chart"):
                        store.delete_chart(ch.id)
                        st.rerun()
                try:
                    import plotly.io as pio

                    fig = pio.from_json(ch.plotly_json)
                    st.plotly_chart(fig, width="stretch", key=f"gallery_{ch.id}")
                except Exception:
                    st.caption("_Chart could not be rendered_")
                st.markdown("---")


def _render_audit_log(store: ConversationStore):
    with st.expander("📜 Query Audit Log", expanded=False):
        entries = store.list_query_audit(limit=25)
        if not entries:
            st.caption(
                "No queries executed yet. Every SQL statement run against your connections will appear here."
            )
            return
        cols = st.columns([1, 1])
        with cols[0]:
            if danger(
                "Clear log", key="audit_clear", help="Permanently delete the query audit log"
            ):
                st.session_state["confirm_audit_clear"] = True
                st.rerun()
        if st.session_state.pop("confirm_audit_clear", False):
            st.warning("This will permanently delete the entire query audit log.")
            cc1, cc2 = st.columns(2)
            with cc1:
                if danger("🗑 Yes, clear all", key="confirm_audit_yes"):
                    store.clear_query_audit()
                    st.rerun()
            with cc2:
                if secondary("✕ Cancel", key="confirm_audit_no"):
                    st.rerun()
        with cols[1]:
            st.caption(f"{len(entries)} recent entries")
        for e in entries:
            icon = "✅" if e["success"] else "❌"
            sql_preview = (e["sql"] or "")[:80].replace("\n", " ")
            ts = str(e["ran_at"])[5:19] if e["ran_at"] else ""
            st.markdown(
                f"`{ts}` {icon} `{e['connection']}` · {e['row_count']} rows · {e['duration_ms']}ms  \n"
                f"`{sql_preview}`",
                help=f"Source: {e['source']}\nFull SQL:\n{e['sql']}\nError: {e.get('error') or 'none'}",
            )


def _render_llm_settings(store: ConversationStore) -> LLMModel | None:
    """Two-section LLM UI: Local (Ollama) primary, Cloud secondary."""
    st.markdown('<div class="sidebar-section">AI Model</div>', unsafe_allow_html=True)

    active = store.get_active_llm_model()
    if active:
        prov_icon = "🦙" if active.provider_type == "ollama" else "☁️"
        st.markdown(
            f"<div style='background:var(--bg-elevated);border:1px solid var(--accent);"
            f"border-radius:var(--r-md);padding:8px 12px;margin-bottom:8px;font-size:13px;"
            f"box-shadow:0 0 0 3px var(--accent-glow);'>"
            f"<span style='color:var(--success);font-size:10px;'>●</span> "
            f"<b>{active.name}</b><br>"
            f"<span style='color:var(--text-muted);font-size:11px;'>"
            f"{prov_icon} {active.model or '(no model)'}"
            f"{f' · used {humanize_relative(active.last_used_at)}' if active.last_used_at else ''}</span>"
            f"</div>",
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            "<div style='background:var(--bg-elevated);border:1px solid var(--border-default);"
            "border-radius:var(--r-md);padding:8px 12px;margin-bottom:8px;font-size:12px;"
            "color:var(--text-muted);'>"
            "⚪ No active model — pick one below"
            "</div>",
            unsafe_allow_html=True,
        )

    editing = _get_editing_model(store)
    _render_ollama_section(store, active, editing)
    _render_cloud_section(store, active, editing)

    st.divider()

    return active


def _get_editing_model(store: ConversationStore) -> LLMModel | None:
    edit_id = st.session_state.get("edit_model_id")
    if not edit_id:
        return None
    m = store.get_llm_model(edit_id)
    if m is None:
        del st.session_state["edit_model_id"]
    return m


def _clear_edit_state():
    st.session_state.pop("edit_model_id", None)


def _render_ollama_section(
    store: ConversationStore, active: LLMModel | None, editing: LLMModel | None = None
):
    """Ollama is the local-first path — show it prominently."""
    with st.expander("🦙 Local (Ollama)", expanded=True):
        if editing and editing.provider_type == "ollama":
            st.markdown(f"**Editing: {editing.name}**")
            with st.form(f"ollama_edit_form_{editing.id}"):
                new_name = st.text_input(
                    "Display name", value=editing.name, key=f"ollama_edit_name_{editing.id}"
                )
                local_models = _get_ollama_models()
                if local_models and editing.model in local_models:
                    cur_idx = local_models.index(editing.model)
                    new_model = st.selectbox(
                        "Model", local_models, index=cur_idx, key=f"ollama_edit_model_{editing.id}"
                    )
                else:
                    new_model = st.text_input(
                        "Model", value=editing.model or "", key=f"ollama_edit_model_{editing.id}"
                    )
                cols = st.columns(2)
                with cols[0]:
                    new_temp = st.slider(
                        "Temp",
                        0.0,
                        2.0,
                        editing.temperature,
                        0.05,
                        key=f"ollama_edit_temp_{editing.id}",
                    )
                with cols[1]:
                    new_tok = st.slider(
                        "Max tok",
                        64,
                        131072,
                        editing.max_tokens,
                        128,
                        key=f"ollama_edit_tok_{editing.id}",
                    )
                btn_cols = st.columns(2)
                with btn_cols[0]:
                    if form_primary("💾 Save"):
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
                            _clear_edit_state()
                            st.success(f"✅ Updated {updated.name}")
                            st.rerun()
                with btn_cols[1]:
                    if form_secondary("✕ Cancel"):
                        _clear_edit_state()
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
                manual_name = st.text_input(
                    "Model", placeholder="llama3.2", key="manual_ollama_model"
                )
                if form_primary("➕ Add"):
                    if manual_name.strip():
                        _add_ollama_model(store, manual_name.strip())
                        st.rerun()
            return

        saved = {m.model: m for m in store.list_llm_models() if m.provider_type == "ollama"}
        st.caption(f"✓ Running · {len(available)} model(s) installed")
        # Note: the legacy explicit "Refresh" button was removed because the
        # Ollama cache auto-expires (``_OLLAMA_CACHE_TTL_S = 30``) and the
        # button's ``st.rerun()`` collided with the renderer's expander
        # state, raising ``StreamlitDuplicateElementKey``.

        unsaved = [m for m in available if m not in saved]
        if unsaved:
            st.markdown("**Available to add:**")
            for m in unsaved[:8]:
                cols = st.columns([5, 1])
                with cols[0]:
                    st.markdown(
                        f"<div style='font-size:12px;color:var(--text-secondary);'>📦 {m}</div>",
                        unsafe_allow_html=True,
                    )
                with cols[1]:
                    # Hash the model name to keep the widget key
                    # alphanumeric (model strings contain colons/slashes
                    # which confuse Streamlit's key parser) AND scope to
                    # the active conversation so a rerun across
                    # session_state cannot collide.
                    import hashlib as _hl

                    conv = st.session_state.get("current_conversation_id", "default")
                    safe = _hl.md5(m.encode()).hexdigest()[:10]
                    if icon_button(
                        "➕",
                        key=f"add_ollama_{conv}_{safe}",
                        help=f"Save {m}",
                    ):
                        _add_ollama_model(store, m)
                        st.rerun()
            if len(unsaved) > 8:
                st.caption(f"+ {len(unsaved) - 8} more — refresh to see all")
            if len(unsaved) > 1:
                conv = st.session_state.get("current_conversation_id", "default")
                if primary(
                    f"➕ Save all {len(unsaved)} models",
                    key=f"save_all_ollama_{conv}",
                ):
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


_PROVIDER_TYPE_LABELS = {}
for _pn, _pc in _PROVIDER_PRESETS.items():
    _PROVIDER_TYPE_LABELS[_pc["provider_type"]] = _pn


def _render_cloud_section(
    store: ConversationStore, active: LLMModel | None, editing: LLMModel | None = None
):
    """Cloud APIs (OpenAI, Anthropic, etc.) — secondary, with their own form."""
    saved_cloud = [m for m in store.list_llm_models() if m.provider_type != "ollama"]
    editing_cloud = editing is not None and editing.provider_type != "ollama"
    expander_label = "☁️ Cloud APIs"
    if editing_cloud:
        expander_label += " ✏️"
    if saved_cloud:
        expander_label += f" ({len(saved_cloud)})"

    with st.expander(expander_label, expanded=bool(saved_cloud) or editing_cloud):
        if saved_cloud:
            # Search filter when many
            show_filter = len(saved_cloud) > 5
            filter_q = ""
            if show_filter:
                filter_q = st.text_input(
                    "🔍 Filter", key="cloud_model_filter", placeholder="Filter by name or model…",
                    label_visibility="collapsed",
                )

            # Group by provider
            groups: dict[str, list[LLMModel]] = {}
            for m in saved_cloud:
                label = _PROVIDER_TYPE_LABELS.get(m.provider_type, m.provider_type)
                if filter_q:
                    q = filter_q.lower()
                    if q not in m.name.lower() and q not in (m.model or "").lower():
                        continue
                groups.setdefault(label, []).append(m)

            for provider_label, models in sorted(groups.items()):
                st.caption(f"☁️ {provider_label} ({len(models)})")
                for m in models:
                    _render_model_row(store, m, active)

        st.markdown("---")

        # The known-models "Use" buttons and the key-clone button must live
        # OUTSIDE ``with st.form(...)`` because Streamlit forbids regular
        # ``st.button`` widgets inside a form. We render the form body first,
        # then the helper buttons, then the form's submit handler. To keep
        # the visual ordering intuitive, we render the form with a
        # ``st.container(border=True)`` wrapper that looks identical to a
        # form, and put the form-submit button at the end via the body.
        if editing and editing.provider_type != "ollama":
            st.markdown(f"**Editing: {editing.name}**")
            form_key = f"cloud_edit_form_{editing.id}"
            scope = editing.id
        else:
            st.caption("Add a cloud model:")
            form_key = "cloud_add_form"
            scope = "new"

        with st.form(form_key, clear_on_submit=(scope == "new")):
            _render_cloud_form_body(store, editing=editing if editing else None)

        # Helper buttons rendered outside the form (so they don't break
        # Streamlit's "forms may only contain form widgets" rule).
        _render_cloud_helpers(store, scope=scope, editing=editing)


def _same_provider_siblings(store: ConversationStore, provider_type: str, base_url: str) -> list[LLMModel]:
    """Return saved cloud models that share the same provider (or base URL for Custom).

    Used by the cloud form to auto-pull a key when the user adds a new model
    of a provider they already configured. Excludes Ollama (local, no key)
    and the model being edited.
    """
    saved = [m for m in store.list_llm_models() if m.provider_type != "ollama"]
    if provider_type == "openai_compatible" and base_url:
        # Custom endpoints share keys by base URL, not provider type
        norm = base_url.rstrip("/").lower()
        return [m for m in saved if (m.base_url or "").rstrip("/").lower() == norm]
    return [m for m in saved if m.provider_type == provider_type]


def _render_cloud_form_body(store: ConversationStore, editing: LLMModel | None = None):
    """Shared body for cloud form: preset, URL/key overrides, model, temp/tokens.

    Improvements over the legacy form:

    1. When the user changes the Provider selectbox on **add** (not edit),
       the Base URL is auto-prefilled with that provider's default. Edit
       mode preserves the user-entered URL so we never silently overwrite
       a custom endpoint.
    2. Known-models list always reflects the currently selected provider,
       and clicking a known model copies it into the model field via a
       "Use" button (one click instead of a copy-paste round trip).
    3. Key-clone from same-provider siblings: if the user leaves the API
       key blank, the form offers to clone the key from any sibling model
       sharing the same provider (or base URL for Custom). The user must
       explicitly opt in via a checkbox — the actual key is never
       pre-entered into the password field.
    """
    is_edit = editing is not None
    preset_names = list(_PROVIDER_PRESETS.keys())
    form_scope = editing.id if is_edit else "new"
    if is_edit:
        for i, p in enumerate(preset_names):
            if _PROVIDER_PRESETS[p]["provider_type"] == editing.provider_type:
                default_idx = i
                break
        else:
            default_idx = preset_names.index("Custom")
    else:
        default_idx = 0

    # Track the previously-selected provider across reruns so we can detect
    # when the user picks a new one and pre-fill the Base URL field.
    prev_preset_key = f"cloud_prev_preset_{form_scope}"
    base_url_key = f"cloud_url_{form_scope}"
    model_field_key = f"cloud_model_{form_scope}"

    preset = st.selectbox(
        "Provider",
        preset_names,
        index=default_idx,
        key=f"cloud_preset_{form_scope}",
    )
    preset_cfg = _PROVIDER_PRESETS[preset]

    # ── Provider change → auto-prefill Base URL (add mode only) ──────────
    prev_preset = st.session_state.get(prev_preset_key)
    user_changed_provider = not is_edit and prev_preset is not None and prev_preset != preset
    st.session_state[prev_preset_key] = preset

    # On edit, never auto-overwrite; otherwise fall back to the preset default.
    if is_edit:
        default_base_url = editing.base_url or ""
        default_model = editing.model or preset_cfg["model"]
    elif user_changed_provider:
        # The user just switched providers in add mode: replace whatever was
        # previously typed with the new preset's defaults. The widget keys
        # are static so Streamlit will pick up ``value=`` on this rerun and
        # continue using it on subsequent reruns (no session_state writes).
        default_base_url = preset_cfg["base_url"]
        default_model = preset_cfg["model"]
    else:
        # First render of this form, or user hasn't changed provider: seed
        # with the preset default so the field isn't empty. On rerun,
        # whatever the user typed will be in session_state for the widget.
        default_base_url = (
            st.session_state.get(base_url_key) or preset_cfg["base_url"]
        )
        default_model = (
            st.session_state.get(model_field_key) or preset_cfg["model"]
        )

    model_name = st.text_input(
        "Model",
        value=default_model,
        key=model_field_key,
        placeholder="gpt-4o, claude-3-5-sonnet, …",
        help=(
            "Pick a model name your provider actually serves. Examples:\n"
            "• OpenAI: `gpt-4o`, `o3-mini`\n"
            "• Groq: `qwen/qwen3-32b`, `qwen/qwen3.6-27b`, `openai/gpt-oss-20b`\n"
            "• DeepSeek: `deepseek-chat`\n"
            "Click the 🔗 button after saving to verify via the server."
        ),
    )

    # ── Known-models list: rendered by ``_render_cloud_helpers`` (outside
    #    the form) because regular ``st.button`` widgets are not allowed
    #    inside ``st.form``. The expander itself, however, lives below
    #    here for layout continuity. We pass the current known-models list
    #    into session_state so the helpers can render the matching buttons.
    known = _KNOWN_MODELS.get(preset) or []
    st.session_state[f"cloud_known_models_{form_scope}"] = known

    name_key = f"cloud_name_{form_scope}"
    display_name = st.text_input(
        "Display name",
        value=(editing.name if editing else "") or f"{preset}: {model_name or preset_cfg['model']}",
        key=name_key,
        placeholder="My Model",
    )

    base_url = st.text_input(
        "Base URL",
        value=default_base_url,
        key=base_url_key,
        placeholder="https://api.example.com/v1",
    )

    # ── API key (form-compatible widget only) ─────────────────────────────
    existing_key = (editing.api_key if editing else "") or ""
    show_key = st.checkbox(
        "Show key", value=False, key=f"cloud_showkey_{form_scope}"
    )
    if editing and existing_key:
        key_placeholder = "Leave empty to keep current key"
        key_help = (
            "Stored locally only (DuckDB at ~/.querydesk/store.duckdb).\n"
            "Leave blank to keep the existing key."
        )
    else:
        key_placeholder = "sk-…"
        key_help = "Stored locally only (DuckDB at ~/.querydesk/store.duckdb)."

    api_key = st.text_input(
        "API key",
        value="",
        type="default" if show_key else "password",
        key=f"cloud_key_{form_scope}",
        placeholder=key_placeholder,
        help=key_help,
    )

    cols = st.columns(2)
    with cols[0]:
        temperature = st.slider(
            "Temp",
            0.0,
            2.0,
            editing.temperature if editing else 0.3,
            0.05,
            key=f"cloud_temp_{form_scope}",
        )
    with cols[1]:
        max_tokens = st.slider(
            "Max tok",
            64,
            131072,
            editing.max_tokens if editing else 4096,
            128,
            key=f"cloud_tok_{form_scope}",
        )

    # Save / Cancel — the actual form-submit buttons. These MUST be present
    # in every render of the form or Streamlit emits "Missing Submit
    # Button" on the client side.
    save_clicked = form_primary("💾 Save" if is_edit else "➕ Add")
    cancel_clicked = (
        form_secondary("✕ Cancel") if is_edit else False
    )

    if save_clicked:
        final_name = display_name.strip() or f"{preset}: {model_name.strip()}"
        if not model_name.strip():
            st.error("Model name is required")
        elif not ((api_key or "").strip() or (editing and existing_key)):
            st.error(
                "API key is required — paste one or click 🔑 Clone key "
                "to reuse a sibling's key."
            )
        else:
            effective_key = (api_key or "").strip() or existing_key
            new = LLMModel(
                id=editing.id if is_edit else str(uuid.uuid4()),
                name=final_name,
                provider_type=preset_cfg["provider_type"],
                api_key=effective_key,
                base_url=base_url,
                model=model_name.strip(),
                temperature=temperature,
                max_tokens=max_tokens,
            )
            if is_edit:
                store.update_llm_model(new)
                _clear_edit_state()
                st.success(f"✅ Updated {new.name}")
            else:
                store.add_llm_model(new)
                if not store.get_active_llm_model():
                    store.set_active_llm_model(new.id)
                st.success(f"✅ Added {new.name}")
            st.rerun()
    elif cancel_clicked:
        _clear_edit_state()
        st.rerun()

    # Persist everything the helpers need into session_state so they can
    # be invoked after this form closes. Per-scope namespace keeps
    # multiple open forms (e.g. add + edit) isolated.
    ctx_key = f"cloud_ctx_{form_scope}"
    st.session_state[ctx_key] = {
        "preset": preset,
        "preset_cfg": preset_cfg,
        "base_url": base_url,
        "is_edit": is_edit,
        "form_scope": form_scope,
        "model_field_key": model_field_key,
        "api_key_is_blank": not ((api_key or "").strip() or existing_key),
    }


def _render_cloud_helpers(
    store: ConversationStore,
    scope: str,
    editing: LLMModel | None,
) -> None:
    """Render helper widgets that must live OUTSIDE the cloud form.

    Two flows cannot go inside ``st.form`` because Streamlit forbids
    non-form widgets there:

    * The known-models "Use" buttons (regular ``st.button``).
    * The sibling-key clone UI (regular ``st.button`` + ``st.selectbox``
      that write back into form-bound widget keys).

    They are rendered after the form closes. We read the form's current
    state from the context dict the body function stashed into
    ``st.session_state[f"cloud_ctx_{scope}"]``.
    """
    ctx_key = f"cloud_ctx_{scope}"
    ctx = st.session_state.get(ctx_key)
    if not ctx:
        return  # Form was not rendered this run (e.g. a different tab)

    preset = ctx["preset"]
    preset_cfg = ctx["preset_cfg"]
    base_url = ctx["base_url"]
    is_edit = ctx["is_edit"]
    form_scope = ctx["form_scope"]
    model_field_key = ctx["model_field_key"]
    api_key_is_blank = ctx.get("api_key_is_blank", True)

    # ── Known-models "Use" buttons ─────────────────────────────────────────
    known = st.session_state.get(f"cloud_known_models_{form_scope}") or []
    if known:
        with st.expander(
            f"📋 Known {preset} models ({len(known)})",
            expanded=False,
        ):
            st.caption("Click **Use** to load a model into the field above.")
            for km in known:
                cols = st.columns([5, 1])
                with cols[0]:
                    st.code(km, language=None)
                with cols[1]:
                    if st.button(
                        "Use",
                        key=f"cloud_known_use_{form_scope}_{km}",
                        width="content",
                    ):
                        st.session_state[model_field_key] = km
                        st.rerun()

    # ── Sibling-key clone ──────────────────────────────────────────────────
    if is_edit:
        return
    siblings = _same_provider_siblings(store, preset_cfg["provider_type"], base_url)
    if siblings and api_key_is_blank:
        st.caption(
            f"🔑 Found {len(siblings)} other "
            f"{preset if preset != 'Custom' else 'endpoint'} model(s) with a stored key."
        )
        clone_cols = st.columns([3, 1])
        with clone_cols[0]:
            sibling_options = {
                f"{s.name} ({s.model})": s for s in siblings
            }
            chosen_label = st.selectbox(
                "Reuse key from",
                options=[""] + list(sibling_options.keys()),
                index=0,
                key=f"cloud_clone_pick_{form_scope}",
                label_visibility="collapsed",
            )
            sibling_for_clone = sibling_options.get(chosen_label) if chosen_label else None
        with clone_cols[1]:
            clone_clicked = st.button(
                "🔑 Clone key",
                key=f"cloud_clone_btn_{form_scope}",
                disabled=sibling_for_clone is None,
                help="Copy the stored key from the selected sibling into the field above.",
                width="content",
            )
            if clone_clicked and sibling_for_clone is not None:
                st.session_state[f"cloud_key_{form_scope}"] = sibling_for_clone.api_key or ""
                st.session_state[f"cloud_showkey_{form_scope}"] = True
                st.toast(
                    f"🔑 Cloned key from {sibling_for_clone.name}",
                    icon="✅",
                )
                st.rerun()
    elif not siblings:
        st.caption(
            f"ℹ️ No other {preset} models saved yet — you'll be the first key on file."
        )


def _model_cost_summary(m: LLMModel) -> str:
    if m.provider_type == "ollama":
        return ""
    from query_desk.utils.costs import _MODEL_PRICES
    key = (m.model or "").lower()
    for prefix in sorted(_MODEL_PRICES.keys(), key=len, reverse=True):
        if prefix in key:
            inp, out = _MODEL_PRICES[prefix]
            return f"${inp:.2f}/{out:.2f} per 1M"
    return ""


def _render_model_row(store: ConversationStore, m: LLMModel, active: LLMModel | None):
    is_active = active is not None and m.id == active.id
    used = humanize_relative(m.last_used_at)
    cost = _model_cost_summary(m)
    model_short = (m.model or "")
    if len(model_short) > 28:
        model_short = model_short[:26] + "…"

    badge = "🟢 " if is_active else ""
    cols = st.columns([7, 1, 1, 1, 1])
    with cols[0]:
        label = f"{badge}{m.name}"
        if st.button(
            label,
            key=f"sel_model_{m.id}",
            width="stretch",
            type="primary" if is_active else "secondary",
            help=f"{m.provider_type} · {m.model or '(no model)'}",
        ):
            store.set_active_llm_model(m.id)
            st.toast(f"✅ Active: {m.name}", icon="🟢")
            st.rerun()
        meta = f"{'🦙' if m.provider_type == 'ollama' else '☁️'} {model_short}"
        if used:
            meta += f" · used {used}"
        if cost:
            meta += f" · {cost}"
        st.caption(meta)
    with cols[1]:
        if icon_button("✏️", key=f"edit_model_btn_{m.id}", help="Edit model"):
            st.session_state["edit_model_id"] = m.id
            st.rerun()
    with cols[2]:
        if icon_button("🔗", key=f"test_model_{m.id}", help="Test model"):
            _test_llm_connection(m)
    with cols[3]:
        if icon_button("⧉", key=f"dup_model_{m.id}", help="Duplicate model"):
            result = store.duplicate_llm_model(m.id, f"{m.name} copy")
            if result:
                st.toast(f"Duplicated as '{result.name}'", icon="⧉")
            st.rerun()
    with cols[4]:
        if icon_button("🗑️", key=f"del_model_{m.id}", help="Delete model"):
            st.session_state[f"confirm_del_model_{m.id}"] = True
            st.rerun()

    if st.session_state.pop(f"confirm_del_model_{m.id}", False):
        st.warning(f"Remove **{m.name}**?")
        cc1, cc2 = st.columns(2)
        with cc1:
            if danger("Yes, delete", key=f"confirm_yes_del_model_{m.id}"):
                store.delete_llm_model(m.id)
                st.toast(f"Removed {m.name}", icon="🗑️")
                st.rerun()
        with cc2:
            if secondary("✕ Cancel", key=f"confirm_no_del_model_{m.id}"):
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
            # 32 tokens is enough for a reasoning model to think briefly
            # and still emit "connected" — the previous value of 10 was
            # consumed entirely by <think>...</think> blocks.
            max_tokens=32,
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


def _render_conversation_card(conv: dict, *, is_current: bool, select_mode: bool) -> tuple[bool, str | None]:
    from query_desk.ui.widgets import action_drawer

    cid = conv["id"]
    title = conv.get("title") or "Untitled"
    disp = title if len(title) <= 42 else title[:40] + "…"
    rel = humanize_relative(conv.get("last_activity_at") or conv["updated_at"])
    nmsg = conv.get("msg_count", 0)
    snippet = (conv.get("last_snippet") or "").strip()
    if len(snippet) > 60:
        snippet = snippet[:58] + "…"
    opened = False
    action: str | None = None

    if select_mode:
        c0, c1, c2, c3 = st.columns([1, 8, 1, 1])
    else:
        c1, c2, c3 = st.columns([8, 1, 1])

    if select_mode:
        with c0:
            checked = st.checkbox(
                "sel", label_visibility="collapsed",
                key=f"sel_{cid}", value=cid in st.session_state.get("_conv_selected", []),
            )
            sel = set(st.session_state.get("_conv_selected", []))
            if checked:
                sel.add(cid)
            else:
                sel.discard(cid)
            st.session_state["_conv_selected"] = sorted(sel)
        title_col, pin_col, act_col = c1, c2, c3
    else:
        title_col, pin_col, act_col = c1, c2, c3

    with title_col:
        pin = "📌 " if conv.get("pinned") else ""
        label = f"{pin}{disp}{' 📦' if conv.get('archived') else ''}"
        if st.button(
            label,
            key=f"conv_open_{cid}",
            width="stretch",
            type="primary" if is_current else "secondary",
        ):
            opened = True
        meta = f"{nmsg} msg · {rel}"
        if snippet:
            meta += f" · {snippet}"
        st.caption(meta)

    with pin_col:
        pin_glyph = "📍" if conv.get("pinned") else "📌"
        if icon_button(pin_glyph, key=f"pin_{cid}", help="Toggle pin"):
            action = "pin"

    with act_col:
        if not conv.get("archived"):
            acts = [("✏️", "Rename"), ("📥", "Archive"), ("🗑️", "Delete")]
        else:
            acts = [("✏️", "Rename"), ("📤", "Restore"), ("🗑️", "Delete")]
        chosen = action_drawer(f"conv_{cid}", acts)
        if chosen:
            action_map = {
                "Rename": "rename", "Archive": "archive", "Restore": "unarchive",
                "Delete": "delete",
            }
            action = action_map.get(chosen)
    return opened, action


def _render_conversations(store: ConversationStore):
    st.markdown('<div class="sidebar-section">Conversations</div>', unsafe_allow_html=True)

    c1, c2, c3 = st.columns([3, 1, 1])
    with c1:
        if primary("➕ New", key="new_conv_btn"):
            conv = store.create_conversation()
            st.session_state.current_conversation_id = conv.id
            st.rerun()
    with c2:
        if icon_button("🗑️", key="del_curr_conv", help="Delete current conversation"):
            st.session_state["confirm_delete_conv"] = True
            st.rerun()
    with c3:
        bulk_mode = st.session_state.get("_conv_bulk_mode", False)
        label = "✕ Sel" if bulk_mode else "☑ Sel"
        if icon_button(label, key="bulk_toggle", help="Select mode" if not bulk_mode else "Exit select mode"):
            st.session_state["_conv_bulk_mode"] = not bulk_mode
            st.session_state.pop("_conv_selected", None)
            st.rerun()

    # Confirmation dialog for current-conversation delete
    if st.session_state.pop("confirm_delete_conv", False):
        cid = st.session_state.get("current_conversation_id")
        if cid:
            conv = store.get_conversation(cid)
            title = conv.title if conv else "?"
            st.warning(f"Delete **{title}**? This cannot be undone.")
            ca1, ca2 = st.columns(2)
            with ca1:
                if danger("Yes, delete conversation", key="confirm_yes_del_conv"):
                    snapshot = {"id": cid, "title": title,
                                "created_at": conv.created_at if conv else None,
                                "model_used": conv.model_used if conv else None}
                    store.delete_conversation(cid)
                    remaining = store.list_conversations()
                    if remaining:
                        st.session_state.current_conversation_id = remaining[0].id
                    else:
                        new = store.create_conversation()
                        st.session_state.current_conversation_id = new.id
                    st.session_state["pending_prompt"] = None
                    _schedule_undo(f"conv_{snapshot['id']}", f"delete '{snapshot['title']}'")
                    st.session_state[f"_undo_data_conv_{snapshot['id']}"] = snapshot
                    st.toast(f"Deleted {title} — undo available for {_UNDO_WINDOW_S}s", icon="🗑️")
                    st.rerun()
            with ca2:
                if secondary("✕ Cancel", key="confirm_no_del_conv"):
                    st.rerun()

    segment = st.pills(
        "View", ["Active", "Archived", "All"],
        default="Active", label_visibility="collapsed",
        key="conv_seg",
    )
    show_archived = segment != "Active"
    st.session_state["conv_show_archived"] = (segment == "Archived")

    all_folders = sorted(
        {(c.folder or "Uncategorized") for c in store.list_conversations(include_archived=True)}
    )
    folder_options = ["All"] + all_folders
    search_q = st.text_input("🔍 Search", key="conv_search", placeholder="Search title, tags, or messages…", label_visibility="collapsed")
    fc1, fc2 = st.columns(2)
    with fc1:
        folder_filter = st.selectbox("Folder", folder_options, key="conv_folder_filter", label_visibility="collapsed")
    with fc2:
        tag_filter = st.text_input("🏷 Tag", key="conv_tag_filter", placeholder="Tag…", label_visibility="collapsed")

    folder_param = None if folder_filter == "All" else folder_filter
    tag_param = tag_filter.strip() or None

    if search_q:
        convs = store.search_conversations(search_q, include_archived=(segment != "Active"))
    else:
        convs = store.list_conversations_summary(
            include_archived=(segment != "Active"),
            folder=folder_param,
            tag=tag_param,
        )

    select_mode = st.session_state.get("_conv_bulk_mode", False)
    if "_conv_selected" not in st.session_state:
        st.session_state["_conv_selected"] = []
    selected_ids = st.session_state["_conv_selected"]

    if select_mode and selected_ids:
        bulk_action = bulk_toolbar(selected_ids, key="conv_bulk")
        if bulk_action == "archive":
            store.bulk_update_conversations(selected_ids, archived=True)
            st.session_state["_conv_selected"] = []
            st.toast(f"Archived {len(selected_ids)} conversation(s)", icon="📥")
            st.rerun()
        elif bulk_action == "delete":
            store.bulk_delete_conversations(selected_ids)
            current = st.session_state.get("current_conversation_id")
            if current in selected_ids:
                remaining = [s["id"] for s in convs if s["id"] not in selected_ids]
                if remaining:
                    st.session_state.current_conversation_id = remaining[0]
            st.session_state["_conv_selected"] = []
            st.toast(f"Deleted {len(selected_ids)} conversation(s)", icon="🗑️")
            st.rerun()
        elif bulk_action == "move":
            st.session_state["_bulk_move_pending"] = True
        elif bulk_action == "clear":
            st.session_state["_conv_selected"] = []
            st.rerun()

    if st.session_state.pop("_bulk_move_pending", False) and selected_ids:
        all_folders_list = sorted(
            {(c.folder or "Uncategorized") for c in store.list_conversations(include_archived=True)}
        )
        move_to = st.selectbox("Move to folder", ["(pick)"] + all_folders_list + ["➕ New..."], key="bulk_move_sel")
        if move_to and move_to not in ["(pick)", "➕ New..."]:
            store.bulk_update_conversations(selected_ids, folder=move_to)
            st.session_state["_conv_selected"] = []
            st.toast(f"Moved to {move_to}", icon="📁")
            st.rerun()

    rename_id = st.session_state.get("conv_rename_id")
    if rename_id:
        conv = store.get_conversation(rename_id)
        if conv:
            with st.container(border=True):
                st.markdown("**Rename**")
                new_title = st.text_input("Title", value=conv.title, key="conv_rename_input")
                r1, r2 = st.columns(2)
                with r1:
                    if primary("💾 Save", key="conv_rename_save"):
                        store.update_conversation_title(rename_id, new_title.strip())
                        st.session_state.pop("conv_rename_id", None)
                        st.rerun()
                with r2:
                    if secondary("✕ Cancel", key="conv_rename_cancel"):
                        st.session_state.pop("conv_rename_id", None)
                        st.rerun()

    def time_bucket(dt):
        if dt is None:
            return ""
        secs = (datetime.now() - dt).total_seconds()
        if secs < 86400:
            return "Today"
        if secs < 172800:
            return "Yesterday"
        if secs < 604800:
            return "Last 7 days"
        return "Older"

    buckets: dict[str, list] = {"📌 Pinned": [], "Today": [], "Yesterday": [], "Last 7 days": [], "Older": []}
    current_cid = st.session_state.get("current_conversation_id")

    for c in convs:
        activity = c.get("last_activity_at") or c["updated_at"]
        if activity is None:
            bucket = "Older"
        elif c.get("pinned"):
            bucket = "📌 Pinned"
        else:
            bucket = time_bucket(activity)
        if bucket not in buckets:
            bucket = "Older"
        buckets[bucket].append(c)

    total_shown = 0
    max_shown = 50
    for bucket_label, bucket_convs in buckets.items():
        if not bucket_convs:
            continue
        st.caption(f"⠀{bucket_label}")
        for c in bucket_convs:
            if total_shown >= max_shown:
                st.caption(f"Showing {max_shown} — refine filters to see more")
                break
            conv_id = c["id"]
            opened, card_action = _render_conversation_card(
                c, is_current=(conv_id == current_cid), select_mode=select_mode
            )
            if opened:
                st.session_state.current_conversation_id = conv_id
                st.rerun()
            if card_action == "rename":
                st.session_state["conv_rename_id"] = conv_id
                st.rerun()
            elif card_action == "pin":
                store.update_conversation_metadata(conv_id, pinned=not c.get("pinned"))
                st.rerun()
            elif card_action == "archive":
                store.update_conversation_metadata(conv_id, archived=True)
                _schedule_undo(f"arch_{conv_id}", f"archive '{c['title']}'")
                st.session_state[f"_undo_data_arch_{conv_id}"] = {"id": conv_id, "title": c["title"]}
                st.toast(f"Archived", icon="📥")
                st.rerun()
            elif card_action == "unarchive":
                store.update_conversation_metadata(conv_id, archived=False)
                st.toast("Restored", icon="📤")
                st.rerun()
            elif card_action == "delete":
                snapshot = {"id": conv_id, "title": c["title"]}
                store.delete_conversation(conv_id)
                if conv_id == current_cid:
                    remaining = [x["id"] for x in convs if x["id"] != conv_id]
                    if remaining:
                        st.session_state.current_conversation_id = remaining[0]
                st.toast(f"Deleted", icon="🗑️")
                st.rerun()
            total_shown += 1

    if total_shown == 0:
        if segment == "Archived":
            st.caption("📦 Nothing archived yet.")
        elif search_q:
            st.caption(f"🔍 No matches for \"{search_q}\".")
        elif folder_param or tag_param:
            st.caption("🔍 No conversations match these filters.")
        else:
            st.caption("💬 No conversations yet — ask a question below to start.")


def _render_connections(store: ConversationStore):
    st.markdown('<div class="sidebar-section">Connections</div>', unsafe_allow_html=True)

    _render_local_tables(store)

    with st.expander("📤 Quick Upload (CSV/Parquet)", expanded=False):
        st.caption(
            "Drop a file to load into the local DuckDB engine. Data persists across restarts."
        )
        quick_file = st.file_uploader(
            "File",
            type=["csv", "parquet", "pq"],
            key="quick_upload",
            label_visibility="collapsed",
        )
        if quick_file is not None:
            _handle_quick_upload(store, quick_file)

    with st.expander("➕ Add Database Connection", expanded=False):
        conn_name = st.text_input(
            "Connection Name", key="conn_name", placeholder="e.g. production, analytics"
        )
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

        if primary("🔌 Connect", key="conn_save"):
            _register_connection(store, conn_name, dialect, conn_str, discover)

    conns = store.list_connections()
    for c in conns:
        if c.name == "_local":
            continue
        table_count = 0
        if c.schema_snapshot:
            table_count = sum(1 for s in c.schema_snapshot if "table" in s and "error" not in s)
        event = _resource_row(
            row_key=f"conn_{c.id}",
            icon_glyph="🔌",
            primary_label=c.name,
            secondary_label=f"`{c.dialect}` · {table_count} table(s)",
            action_glyph="🔄",
            action_tooltip="Refresh schema",
            remove_tooltip="Remove connection",
        )
        if event == "action":
            _refresh_connection(store, c)
        if _confirm_remove(
            row_key=f"conn_{c.id}",
            message=(
                f"Remove connection **{c.name}**? "
                "Saved queries that target it will fail."
            ),
            on_confirm=lambda c=c: _remove_connection_with_undo(store, c),
        ):
            st.toast(
                f"Removed {c.name} — undo available for {_UNDO_WINDOW_S}s",
                icon="🗑️",
            )
            st.rerun()

    st.divider()


def _register_connection(
    store: ConversationStore, name: str, dialect: str, conn_str: str, discover: bool = True
):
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


def _remove_connection_with_undo(store: ConversationStore, conn: Connection) -> None:
    """Remove a connection and stage a one-shot undo entry.

    Captures a snapshot of the connection's identifying fields so a user
    who regrets the delete can restore via the Undo pill in the sidebar.
    """
    snap = {"id": conn.id, "name": conn.name, "dialect": conn.connection_string}
    _remove_connection(store, conn)
    undo_key = f"conn_{conn.id}"
    _schedule_undo(undo_key, f"remove connection '{conn.name}'")
    st.session_state[f"_undo_data_{undo_key}"] = snap


def _remove_connection(store: ConversationStore, conn: Connection):
    store.delete_connection(conn.name)
    if "sql_executor" in st.session_state:
        st.session_state.sql_executor.remove_engine(conn.name)


def _render_platforms(store: ConversationStore):
    """Platforms sub-section inside the Data tab.

    Hosts registered PlatformConnection entries (Salesforce, HubSpot, ...)
    with add / test / edit / delete UI that mirrors the SQL Connections UX.
    """
    st.markdown(
        '<div class="sidebar-section">Platforms</div>', unsafe_allow_html=True
    )
    st.caption(
        "Non-SQL data sources (Salesforce, HubSpot, ...). The LLM calls them as "
        "tool calls and results flow through the same viz + follow-up pipeline."
    )

    with st.expander("➕ Add Platform Connection", expanded=False):
        platform_key = st.selectbox(
            "Platform",
            list(_PLATFORM_PRESETS.keys()),
            format_func=lambda k: _PLATFORM_PRESETS[k]["label"],
            key="platform_add_select",
        )
        preset = _PLATFORM_PRESETS[platform_key]
        st.caption(preset["help"])

        plat_name = st.text_input(
            "Connection Name",
            key="platform_add_name",
            placeholder="e.g. sf-prod, hubspot-main",
        )

        needs_url = preset["needs_instance_url"]
        instance_url = None
        if needs_url:
            instance_url = st.text_input(
                "Instance URL",
                key="platform_add_url",
                placeholder="https://myorg.my.salesforce.com",
            )

        api_version = None
        if preset["needs_api_version"]:
            api_version = st.text_input(
                "API Version",
                value=preset.get("default_api_version") or "",
                key="platform_add_ver",
            )

        extra: dict = {}
        for field_name in preset.get("extra_fields", []):
            extra[field_name] = st.text_input(
                field_name.replace("_", " ").title(), key=f"platform_add_{field_name}"
            )

        # OAuth option (Phase 2): only Salesforce for now.
        from query_desk.platforms.oauth import list_oauth_supported_platforms

        oauth_supported = list_oauth_supported_platforms()
        use_oauth = (
            platform_key in oauth_supported
            and st.checkbox(
                "Connect via OAuth (recommended)",
                value=False,
                key="platform_use_oauth",
                help="Opens the platform's consent screen. Tokens auto-refresh.",
            )
        )

        token = None
        client_id = None
        client_secret = None
        if use_oauth:
            client_id = st.text_input("Connected App Consumer Key", key="platform_oauth_client_id")
            client_secret = st.text_input(
                "Connected App Consumer Secret",
                type="password",
                key="platform_oauth_client_secret",
            )
            st.caption(
                "After saving, click **Start OAuth Flow** to authorize QueryDesk in your browser."
            )
        else:
            token = st.text_input(
                "Access Token",
                type="password",
                key="platform_add_token",
                help="Stored in OS keyring (macOS Keychain / Windows Credential Manager / Linux Secret Service).",
            )

        if primary("🔌 Test & Save", key="platform_save"):
            _register_platform(
                store,
                platform_key,
                plat_name,
                instance_url=instance_url,
                api_version=api_version,
                extra=extra,
                token=token,
                use_oauth=use_oauth,
                oauth_client_id=client_id,
                oauth_client_secret=client_secret,
            )

    # OAuth flow launcher
    if st.session_state.get("pending_oauth_flow"):
        _render_oauth_flow(store)

    conns = store.list_platform_connections()
    if conns:
        for c in conns:
            label = _PLATFORM_PRESETS.get(c.platform, {}).get("label", c.platform)
            secondary = f"`{label}`"
            if c.instance_url:
                secondary += f" · `{c.instance_url}`"
            event = _resource_row(
                row_key=f"platform_{c.id}",
                icon_glyph="☁️",
                primary_label=c.name,
                secondary_label=secondary,
                action_glyph="🔗",
                action_tooltip="Test connection (whoami)",
                remove_tooltip="Remove platform connection",
            )
            if event == "action":
                _test_platform(store, c)
            if _confirm_remove(
                row_key=f"platform_{c.id}",
                message=(
                    f"Remove platform **{c.name}**? "
                    "The stored token will be deleted."
                ),
                on_confirm=lambda c=c: store.delete_platform_connection(c.id),
            ):
                st.toast(f"Removed {c.name}", icon="🗑️")
                st.rerun()

    st.divider()


def _register_platform(
    store: ConversationStore,
    platform: str,
    name: str,
    *,
    instance_url: str | None,
    api_version: str | None,
    extra: dict,
    token: str | None,
    use_oauth: bool = False,
    oauth_client_id: str | None = None,
    oauth_client_secret: str | None = None,
) -> None:
    if not name:
        st.error("Connection name is required")
        return
    if not use_oauth and not token:
        st.error("Access token is required (or enable OAuth)")
        return
    if use_oauth and not (oauth_client_id and oauth_client_secret):
        st.error("OAuth requires both Consumer Key and Consumer Secret")
        return
    preset = _PLATFORM_PRESETS.get(platform, {})
    if preset.get("needs_instance_url") and not instance_url and not use_oauth:
        st.error("Instance URL is required for this platform")
        return

    auth_kind = "oauth2" if use_oauth else ("bearer" if platform == "hubspot" else "access_token")
    extra_clean = {k: v for k, v in extra.items() if v}
    if use_oauth:
        extra_clean["oauth_client_id"] = oauth_client_id
        extra_clean["oauth_client_secret"] = oauth_client_secret

    conn = PlatformConnection(
        name=name,
        platform=platform,
        instance_url=(instance_url or "").strip() or None,
        api_version=(api_version or "").strip() or None,
        extra=extra_clean,
        auth_kind=auth_kind,
    )

    if use_oauth:
        # Don't whoami() — the connection isn't authorized yet. Instead, save
        # the (unauthorized) entry, queue an OAuth flow, and prompt the user
        # to authorize in their browser.
        try:
            saved = store.save_platform_connection(
                conn,
                token=oauth_client_secret,  # store the client secret in keyring
            )
        except Exception as e:
            st.error(f"Save failed: {e}")
            return
        # Queue an OAuth flow — the user clicks "Start" to open the consent page
        st.session_state["pending_oauth_flow"] = {
            "conn_id": saved.id,
            "conn_name": saved.name,
            "platform": platform,
            "client_id": oauth_client_id,
        }
        st.success(f"✅ Saved '{saved.name}' — now start the OAuth flow below.")
        st.rerun()
        return

    # Token-paste path
    try:
        connector_cls = _platform_connector_class(platform)
        probe = connector_cls(conn)
        info = probe.whoami()
        label = info.get("name") or info.get("username") or info.get("first_owner") or "user"
        st.toast(f"✅ Connected as {label}", icon="🔗")
    except Exception as e:
        st.error(f"Connection test failed: {e}")
        return

    saved = store.save_platform_connection(conn, token=token)
    st.success(f"✅ Saved platform connection '{saved.name}'")
    st.rerun()


def _render_oauth_flow(store: ConversationStore):
    """Render the OAuth 'Start flow / paste callback URL' UI for a queued connection.

    Streamlit can't run an HTTP server, so the user pastes the redirect URL
    (or the auth code) after authorizing in their browser.

    Security: every authorize URL includes a CSRF state token bound to the
    connection we're authorizing. On callback we verify the state matches
    before exchanging the code, defending against login-CSRF / mix-up
    attacks where an attacker substitutes their own redirect.
    """
    from query_desk.platforms.oauth import (
        apply_bundle_to_connection,
        build_authorize_url,
        exchange_code_for_token,
        generate_state,
        get_oauth_provider,
        verify_state,
    )

    state = st.session_state["pending_oauth_flow"]
    platform = state["platform"]
    conn_name = state["conn_name"]
    client_id = state["client_id"]

    conn = store.get_platform_connection(conn_name)
    if conn is None:
        st.session_state.pop("pending_oauth_flow", None)
        st.error("Connection was deleted before OAuth completed.")
        return

    cfg = get_oauth_provider(platform)
    redirect_uri = (conn.extra or {}).get("oauth_redirect_uri") or cfg.get(
        "redirect_uri_default", "http://localhost:8501/?platform=oauth_callback"
    )
    login_url = (conn.extra or {}).get("oauth_login_url")

    # Reuse the state token if we've already generated one for this flow,
    # otherwise create a fresh one bound to this connection. The token is
    # stored in `pending_oauth_flow` so it persists across reruns.
    state_token = state.get("state_token")
    if not state_token:
        state_token = generate_state(platform=platform, connection_id=conn.id)
        state["state_token"] = state_token
        st.session_state["pending_oauth_flow"] = state

    st.markdown(f"### 🔐 OAuth flow: {conn_name}")
    authorize_url = build_authorize_url(
        platform=platform,
        client_id=client_id,
        redirect_uri=redirect_uri,
        login_url=login_url,
        state=state_token,
    )
    st.write(
        f"Click [Open Salesforce consent]({authorize_url}) in your browser. "
        "After authorizing, copy the **redirect URL** from your browser's "
        "address bar and paste it below (we'll extract the code automatically)."
    )
    pasted = st.text_input("Redirect URL (or just the `code=...` value)", key="oauth_pasted")

    if pasted:
        from urllib.parse import parse_qs, urlparse

        # Extract both `code` and `state` from the pasted URL so we can
        # verify the CSRF token before exchanging.
        code = pasted
        received_state = ""
        if "://" in pasted:
            parsed = urlparse(pasted)
            qs = parse_qs(parsed.query)
            code = (qs.get("code") or [pasted])[0]
            received_state = (qs.get("state") or [""])[0]

        # CSRF check: the state we sent must round-trip back from the
        # authorization server. If they don't match, this isn't our flow.
        if received_state != state_token:
            st.error(
                "OAuth state mismatch — this redirect URL does not belong to "
                "the flow you started. Possible causes: the URL was tampered "
                "with, or you pasted the URL from a different connection."
            )
            return
        if not verify_state(
            received=received_state,
            expected_platform=platform,
            expected_connection_id=conn.id,
        ):
            st.error(
                "OAuth state is invalid or expired (10 min TTL). "
                "Please restart the flow."
            )
            return

        try:
            bundle = exchange_code_for_token(
                platform=platform,
                code=code,
                client_id=client_id,
                client_secret=(conn.extra or {}).get("oauth_client_secret"),
                redirect_uri=redirect_uri,
                login_url=login_url,
            )
            apply_bundle_to_connection(conn, bundle)
            # Persist updated connection (extra + instance_url + keyring token)
            store.save_platform_connection(conn, token=bundle["access_token"])
            st.success(f"✅ OAuth complete — {conn.name} is connected!")
            st.session_state.pop("pending_oauth_flow", None)
            st.rerun()
        except Exception as e:
            st.error(f"OAuth exchange failed: {e}")

    if secondary("✕ Cancel OAuth", key="cancel_oauth"):
        st.session_state.pop("pending_oauth_flow", None)
        st.rerun()


def _test_platform(store: ConversationStore, conn: PlatformConnection) -> None:
    try:
        connector_cls = _platform_connector_class(conn.platform)
        probe = connector_cls(conn)
        info = probe.whoami()
        st.toast(f"✅ Connected to {conn.name}", icon="🔗")
        st.session_state[f"_platform_test_{conn.id}"] = info
    except Exception as e:
        st.error(f"Test failed for {conn.name}: {e}")


def _platform_connector_class(platform: str):
    """Lazy import helper so the sidebar pulls in connector code only on demand."""
    if platform == "salesforce":
        from query_desk.platforms.connectors.salesforce import SalesforceConnector

        return SalesforceConnector
    if platform == "hubspot":
        from query_desk.platforms.connectors.hubspot import HubSpotConnector

        return HubSpotConnector
    if platform == "stripe":
        from query_desk.platforms.connectors.stripe import StripeConnector

        return StripeConnector
    if platform == "zendesk":
        from query_desk.platforms.connectors.zendesk import ZendeskConnector

        return ZendeskConnector
    raise ValueError(f"Unsupported platform: {platform}")


def _render_local_tables(store: ConversationStore):
    """Show all tables currently in the local DuckDB.

    Uses SQLExecutor's public ``list_local_tables()`` API instead of
    reaching into the private ``_engines`` dict.
    """
    sql_executor = st.session_state.get("sql_executor")
    tables = sql_executor.list_local_tables() if sql_executor else []
    if not tables:
        st.caption("_local: (empty)")
        return
    st.caption(f"_local: **{len(tables)}** table(s)")
    for t in tables[:8]:
        st.markdown(
            f"<div style='font-size:11px;color:var(--text-secondary);margin:2px 0;'>"
            f"📊 <b>{t['name']}</b> · {t['rows']:,} rows</div>",
            unsafe_allow_html=True,
        )
    if len(tables) > 8:
        st.caption(f"+ {len(tables) - 8} more")

    if danger(
        "Drop all _local tables",
        key="drop_local_btn",
        help="Permanently delete every table in the local DuckDB engine",
    ):
        st.session_state["confirm_drop_local"] = True
        st.rerun()

    if st.session_state.pop("confirm_drop_local", False):
        st.warning(f"Drop **all {len(tables)}** _local tables? This cannot be undone.")
        cc1, cc2 = st.columns(2)
        with cc1:
            if danger("Yes, drop all tables", key="confirm_yes_drop"):
                engine = sql_executor.get_local_engine() if sql_executor else None
                if engine:
                    from sqlalchemy import text as _text

                    with engine.connect() as conn:
                        for t in tables:
                            try:
                                conn.execute(_text(f'DROP TABLE IF EXISTS "{t["name"]}"'))
                                conn.commit()
                            except Exception:
                                pass
                    from query_desk.app import _refresh_local_schema

                    _refresh_local_schema()
                    st.toast(f"Dropped {len(tables)} tables", icon="🗑️")
                    st.rerun()
        with cc2:
            if secondary("✕ Cancel", key="confirm_no_drop"):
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

        engine = st.session_state.sql_executor.get_local_engine()
        if not engine:
            st.error("Local engine not initialized")
            return

        df.to_sql(tname, engine, if_exists="replace", index=False)
        cid = st.session_state.current_conversation_id
        from query_desk.app import _refresh_local_schema, _set_last

        _set_last(df, f"SELECT * FROM {tname}", cid, "_local")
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
    """Recent loaded files (read-only). Uses the unified _resource_row
    so visual spacing matches Connections and Platforms panels."""
    files = st.session_state.get("recent_files", [])
    if not files:
        return
    st.markdown('<div class="sidebar-section">Recent Files</div>', unsafe_allow_html=True)
    for i, f in enumerate(files[:5]):
        path = Path(f)
        # Synthesize a stable row_key so the widget keys don't collide
        # with conn_/platform_ rows that use real ids.
        _resource_row(
            row_key=f"recent_{i}_{path.name}",
            icon_glyph="📂",
            primary_label=path.name,
            secondary_label=str(path.parent),
        )
    st.divider()


def _render_plugins_panel():
    """Plugin access panel — global toggles + per-conversation overrides.

    UX hierarchy:
        1. Toggle each plugin ON/OFF globally (persisted in DuckDB)
        2. For the current conversation, override the global default
        3. Show source + short description so users know what's available
    """
    from query_desk.plugins.access import is_enabled

    registry = st.session_state.get("plugin_registry")
    store = st.session_state.get("store")
    agent_router = st.session_state.get("agent_router")
    if registry is None:
        return

    with st.expander("🧩 Plugins", expanded=False):
        names = registry.names()
        if not names:
            st.caption("No plugins loaded.")
            return

        # ── 1. Global on/off toggles ────────────────────────────────
        st.markdown("**Global access** — default for all new conversations")
        try:
            global_settings = store.get_plugin_settings() if store else {}
        except Exception:
            global_settings = {}

        # Ensure per-conversation override dict exists
        if "plugin_overrides" not in st.session_state:
            st.session_state["plugin_overrides"] = {}

        sources = registry.sources()
        for name in names:
            plugin = registry.get(name)
            source_kind = "built-in" if "built-in" in sources.get(name, "") else "user"
            col1, col2 = st.columns([4, 1])
            with col1:
                st.markdown(
                    f"**{name}**  \n"
                    f"<span style='font-size:11px;color:var(--text-secondary);'>"
                    f"{source_kind} · {plugin.DESCRIPTION[:80]}"
                    f"{'…' if len(plugin.DESCRIPTION) > 80 else ''}</span>",
                    unsafe_allow_html=True,
                )
            with col2:
                # Current effective state (for the active conversation)
                current = is_enabled(
                    name,
                    registered=names,
                    global_settings=global_settings,
                    overrides=st.session_state["plugin_overrides"],
                    conversation_id=st.session_state.get(
                        "current_conversation_id"
                    ),
                )
                # Toggle the GLOBAL default
                if st.checkbox(
                    "enabled",
                    value=current,
                    key=f"plugin_global_toggle_{name}",
                    help="Toggle globally (persists across conversations).",
                    label_visibility="collapsed",
                ):
                    # Persist True
                    if store and (global_settings.get(name, True) is not True):
                        try:
                            store.set_plugin_enabled(name, True)
                            global_settings[name] = True
                        except Exception:
                            pass
                else:
                    if store and global_settings.get(name, True):
                        try:
                            store.set_plugin_enabled(name, False)
                            global_settings[name] = False
                        except Exception:
                            pass

        # ── 2. Reset to defaults ────────────────────────────────────
        cols = st.columns([1, 1, 4])
        with cols[0]:
            if st.button("Reset all", key="plugin_reset_all"):
                try:
                    if store:
                        store.reset_plugin_settings()
                    st.session_state["plugin_overrides"] = {}
                    st.toast("All plugins reset to default-on", icon="♻️")
                    st.rerun()
                except Exception as e:
                    st.error(f"Reset failed: {e}")
        with cols[1]:
            reload = st.button(
                "🔄 Reload user plugins",
                key="plugin_reload_user",
                help="Re-scan ~/.querydesk/plugins/ for newly added files.",
            )
            if reload:
                try:
                    user_dir = Path.home() / ".querydesk" / "plugins"
                    from query_desk.plugins import (
                        build_default_registry,
                        load_user_plugins,
                    )

                    registry_extra = load_user_plugins(user_dir)
                    new_plugin_names = [p.NAME for p, _ in registry_extra]
                    if registry is not None:
                        for p, src in registry_extra:
                            registry.register(p, source=src)
                    st.toast(
                        f"Loaded {len(new_plugin_names)} user plugin(s)",
                        icon="🧩",
                    )
                    st.rerun()
                except Exception as e:
                    st.error(f"Reload failed: {e}")

        user_dir = Path.home() / ".querydesk" / "plugins"
        st.caption(f"Drop custom plugins in `{user_dir}`")

        # ── 3. Per-conversation override ────────────────────────────
        active_conv_id = st.session_state.get("current_conversation_id")
        if active_conv_id:
            st.divider()
            st.markdown(
                f"**This conversation** (`{active_conv_id[:8]}…`) — overrides global access"
            )
            per_conv = st.session_state["plugin_overrides"].setdefault(active_conv_id, {})
            for name in names:
                plugin = registry.get(name)
                # Compute effective global default
                global_default_on = global_settings.get(name, True)
                cols = st.columns([3, 2])
                with cols[0]:
                    st.markdown(
                        f"<span style='font-size:12px;'>{name}</span>",
                        unsafe_allow_html=True,
                    )
                with cols[1]:
                    # Triple-state-ish: explicit "follow global" (absent from dict),
                    # on (per_conv[name] = True), off (per_conv[name] = False)
                    has_override = name in per_conv
                    cur = per_conv.get(name, global_default_on)
                    new_state = st.selectbox(
                        "State",
                        options=["follow global", "on (override)", "off (override)"],
                        index=0 if not has_override else (1 if cur else 2),
                        key=f"plugin_per_conv_{active_conv_id}_{name}",
                        label_visibility="collapsed",
                    )
                    if new_state == "follow global":
                        if has_override:
                            per_conv.pop(name, None)
                    elif new_state == "on (override)":
                        per_conv[name] = True
                        # Push to router so dispatch honors it immediately
                        if agent_router is not None:
                            try:
                                agent_router.conversation_id = active_conv_id
                                agent_router.set_plugin_override(
                                    active_conv_id, name, True
                                )
                            except Exception:
                                pass
                    elif new_state == "off (override)":
                        per_conv[name] = False
                        if agent_router is not None:
                            try:
                                agent_router.conversation_id = active_conv_id
                                agent_router.set_plugin_override(
                                    active_conv_id, name, False
                                )
                            except Exception:
                                pass
                    # Note: the render label "label" was computed before the selectbox;
                    # we keep it for the heading only. No-op for behaviour.


def _render_shortcuts():
    st.markdown('<div class="sidebar-section">Commands</div>', unsafe_allow_html=True)
    st.markdown(
        "<div style='font-size:11px;color:var(--text-muted);line-height:1.7;'>"
        "<code>/help</code> — all commands<br>"
        "<code>/load &lt;path&gt;</code> — load CSV<br>"
        "<code>/sql &lt;query&gt;</code> — run SQL<br>"
        "<code>/export</code> — save last results<br>"
        "<code>/new</code> · <code>/clear</code>"
        "</div>",
        unsafe_allow_html=True,
    )
    st.divider()


def _render_settings_backup(store: ConversationStore):
    with st.expander("💾 Settings Backup", expanded=False):
        include_keys = st.checkbox(
            "Include API keys in export", value=False, key="backup_include_keys"
        )
        payload = json.dumps(store.export_settings(include_api_keys=include_keys), indent=2)
        st.download_button(
            "📥 Export connections & models",
            payload,
            "querydesk_settings.json",
            "application/json",
            width="stretch",
            key="export_settings",
        )

        st.divider()

        uploaded = st.file_uploader(
            "Import JSON", type=["json"], key="import_settings_file", label_visibility="collapsed"
        )
        if uploaded is not None:
            try:
                data = json.loads(uploaded.read().decode("utf-8"))
                if not isinstance(data, dict) or "connections" not in data or "models" not in data:
                    st.error("Invalid backup file format")
                    return
                skip_existing = st.checkbox(
                    "Skip existing names", value=True, key="import_skip_existing"
                )
                if primary("📤 Import", key="import_settings_btn"):
                    c_added, m_added = store.import_settings(data, skip_existing=skip_existing)
                    # Re-register newly imported connections
                    from query_desk.app import _register_connection_engine

                    for c in data.get("connections", []):
                        name = c.get("name")
                        if name and name != "_local":
                            _register_connection_engine(name)
                    st.toast(f"Imported {c_added} connection(s) and {m_added} model(s)", icon="✅")
                    st.rerun()
            except Exception as e:
                st.error(f"Import failed: {e}")


def _render_job_result(job: dict, result: dict):
    """Render a job result detail popover."""
    if result.get("success"):
        st.success(f"✅ {result.get('rows', 0)} rows returned")
    else:
        st.error(f"❌ {result.get('error', 'Failed')}")
    if result.get("columns"):
        st.caption(f"Columns: {', '.join(result['columns'][:8])}")
    if result.get("preview"):
        with st.expander("Preview (top 5)", expanded=False):
            st.code(result["preview"], language="text")
    st.caption(f"Ran at: {result.get('ran_at', '?')[:19]}")


def render_jobs_panel(store: ConversationStore):
    st.markdown('<div class="sidebar-section">⏰ Scheduled Jobs</div>', unsafe_allow_html=True)

    if "job_manager" not in st.session_state or st.session_state.job_manager is None:
        st.caption("Scheduler unavailable")
        return

    jm = st.session_state.job_manager
    jobs = jm.get_jobs()
    connections = store.list_connections()

    if not jobs:
        st.caption("No scheduled jobs yet")

    for job in jobs[:5]:
        job_result = jm.get_result(job["id"])
        result_icon = (
            "✅"
            if (job_result and job_result.get("success"))
            else "❌"
            if (job_result and not job_result.get("success"))
            else ""
        )
        result_detail = ""
        if job_result:
            status_parts = []
            if job_result.get("success"):
                status_parts.append(f"{job_result.get('rows', 0)} rows")
            else:
                err = job_result.get("error", "")[:50]
                if err:
                    status_parts.append(f"⚠️ {err}")
            if job_result.get("ran_at"):
                ran_at = job_result["ran_at"]
                if len(ran_at) > 19:
                    ran_at = ran_at[:19]
                status_parts.append(f"@{ran_at.split('T')[1]}")
            result_detail = " · ".join(status_parts)

        with st.container():
            st.markdown(f"**{job['name']}** {result_icon}  \n⏰ {job.get('next_run', '?')}")
            _render_next_run_preview(job)
            if result_detail:
                st.caption(result_detail)
            cols = st.columns(4)
            with cols[0]:
                if icon_button("▶️", key=f"run_{job['id']}", help="Run job now"):
                    from query_desk.scheduler.job_manager import _dispatch_job

                    result = _dispatch_job(job["id"])
                    st.toast(
                        f"{'✅' if result.get('success') else '❌'} {job['name']}: {result.get('rows', 0)} rows"
                        if result.get("success")
                        else f"❌ {job['name']}: {result.get('error', 'failed')}"
                    )
                    st.rerun()
            with cols[1]:
                if icon_button("⏸️", key=f"pause_{job['id']}", help="Pause job"):
                    jm.pause_job(job["id"])
                    st.rerun()
            with cols[2]:
                if icon_button("📊", key=f"result_{job['id']}", help="Toggle result panel"):
                    st.session_state[f"_show_job_result_{job['id']}"] = not st.session_state.get(
                        f"_show_job_result_{job['id']}", False
                    )
                    st.rerun()
            with cols[3]:
                if icon_button("🗑️", key=f"del_job_{job['id']}", help="Delete job"):
                    snap = {"id": job["id"], "name": job["name"]}
                    jm.remove_job(job["id"])
                    store.delete_job_config(job["id"])
                    undo_key = f"job_{job['id']}"
                    _schedule_undo(undo_key, f"delete job '{job['name']}'")
                    st.session_state[f"_undo_data_{undo_key}"] = snap
                    st.toast(f"Deleted job '{job['name']}' — undo available for {_UNDO_WINDOW_S}s", icon="🗑️")
                    st.rerun()

        if st.session_state.get(f"_show_job_result_{job['id']}") and job_result:
            _render_job_result(job, job_result)

    # Recent run history + failure alert
    runs = store.list_job_runs(limit=10)
    failed = [r for r in runs if not r.get("success")]
    if failed:
        with st.container():
            st.warning(f"⚠️ {len(failed)} recent job failure(s)")
    if runs:
        with st.expander("🕘 Recent Runs", expanded=False):
            for r in runs:
                icon = "✅" if r.get("success") else "❌"
                ts = str(r.get("ran_at", ""))
                if len(ts) > 19:
                    ts = ts[:19]
                st.markdown(
                    f"{icon} **{r.get('job_name', '?')}** · {r.get('rows', 0)} rows · {r.get('duration_ms', 0)}ms<br>"
                    f"<span style='font-size:11px;color:var(--text-muted);'>{ts}</span>",
                    unsafe_allow_html=True,
                )
                if not r.get("success") and r.get("error"):
                    st.caption(f"⚠️ {r['error'][:80]}")

    st.divider()

    # ── Create Job ──────────────────────────────────────────────────────
    if st.session_state.get("_show_create_job"):
        _render_create_job_form(store, jm, connections)
    else:
        if secondary("➕ Create Job", key="create_job_btn"):
            st.session_state._show_create_job = True
            st.rerun()


def _list_tables_for_connection(conn_name: str) -> list[str]:
    """Get table names for a connection, using schema_snapshot or engine inspection."""
    from sqlalchemy import inspect

    conns = []
    for c in st.session_state.get("_sidebar_connections", []):
        if c.name == conn_name:
            conns.append(c)
    for c in conns:
        if c.schema_snapshot:
            tables = [
                s.get("table", "")
                for s in c.schema_snapshot
                if isinstance(s, dict) and s.get("table")
            ]
            if tables:
                return sorted(tables)

    engine = st.session_state.get("sql_executor", None)
    if engine:
        e = engine._engines.get(conn_name)
        if e is not None:
            try:
                return sorted(inspect(e).get_table_names())
            except Exception:
                pass
    return []


def _render_create_job_form(store: ConversationStore, jm, connections: list):
    st.markdown("**Create Job**")

    # Cache connections for _list_tables_for_connection
    st.session_state["_sidebar_connections"] = connections

    job_type = st.radio(
        "Job type", ["SQL query", "REST API"], horizontal=True, key="_create_job_type"
    )

    with st.form("create_job_form", clear_on_submit=True):
        name = st.text_input("Job name", placeholder="e.g. Daily revenue report")

        sql = ""
        rest_url = ""
        connection_name = "_local"
        if job_type == "SQL query":
            conn_names = [c.name for c in connections]
            if not conn_names:
                conn_names = ["_local (DuckDB)"]
            connection_name = st.selectbox("Connection", conn_names, key="_create_job_conn")
            sql = st.text_area(
                "SQL query",
                height=100,
                placeholder="SELECT date, SUM(amount) FROM orders GROUP BY 1",
            )
        else:
            rest_url = st.text_input(
                "REST URL", placeholder="https://api.example.com/metrics", key="_create_job_url"
            )

        preset = st.selectbox("Schedule", _PRESET_NAMES, index=0, key="_create_job_schedule")
        cron_expression = _SCHEDULE_PRESETS[preset]
        if preset == "Custom (cron)":
            cron_expression = st.text_input(
                "Cron expression", placeholder="0 */2 * * *", value="0 */2 * * *"
            )

        submitted = form_primary("Save Job")

    target_table = ""
    if job_type == "SQL query":
        current_conn = st.session_state.get(
            "_create_job_conn", conn_names[0] if conn_names else "_local"
        )
        if current_conn == "_local (DuckDB)":
            current_conn = "_local"
        connection_name = current_conn
        existing_tables = _list_tables_for_connection(current_conn)
        target_option = st.selectbox(
            "Target table (optional — where results are saved)",
            ["(none)"] + existing_tables + ["➕ New table..."],
            key="_create_job_target_sel",
        )
        if target_option == "➕ New table...":
            target_table = st.text_input(
                "New table name", placeholder="results_daily_revenue", key="_create_job_target_new"
            )
        elif target_option != "(none)":
            target_table = target_option

    is_sql = job_type == "SQL query"
    has_payload = bool(sql) if is_sql else bool(rest_url)
    if submitted and name and has_payload:
        # Validate cron expression before saving
        try:
            from apscheduler.triggers.cron import CronTrigger

            CronTrigger.from_crontab(cron_expression)
        except Exception as e:
            st.error(f"Invalid cron expression: {e}")
            return
        job_id = f"job_{uuid.uuid4().hex[:12]}"

        store.save_job_config(
            job_id=job_id,
            name=name,
            job_type="sql" if is_sql else "rest",
            schedule=cron_expression,
            connection_name=connection_name if is_sql else None,
            sql=sql if is_sql else None,
            target_table=target_table or None if is_sql else None,
            rest_url=rest_url if not is_sql else None,
        )

        if is_sql:
            jm.add_sql_job(
                job_id=job_id,
                name=name,
                cron_schedule=cron_expression,
                connection_name=connection_name,
                sql=sql,
                target_table=target_table or None,
            )
        else:
            jm.add_rest_job(
                job_id=job_id,
                name=name,
                cron_schedule=cron_expression,
                rest_url=rest_url,
            )

        st.session_state._show_create_job = False
        st.toast(f"Job '{name}' created")
        st.rerun()
    elif submitted and (not name or not has_payload):
        st.error("Job name and payload are required")

    secondary(
        "✕ Cancel",
        key="cancel_create_job",
        on_click=lambda: st.session_state.update({"_show_create_job": False}),
    )

from __future__ import annotations

import json

import pandas as pd
import plotly.io as pio
import streamlit as st

from query_desk.db import ConversationStore
from query_desk.models import Message, MessageRole, ToolCall


def result_caption(shown: int, row_count: int, col_count: int) -> str:
    """Caption for a history-replayed result table.

    History stores only the preview rows, so when fewer rows are displayed
    than ``row_count``, the caption must say so instead of claiming the full
    count. Pure function — extracted for testability.
    """
    if row_count > shown:
        return f"{shown:,} of {row_count:,} rows shown — preview × {col_count} columns"
    return f"{row_count:,} rows × {col_count} columns"


def render_message(
    msg: Message,
    store: ConversationStore,
    round_num: int | None = None,
    row_count: int | None = None,
):
    if msg.role == MessageRole.user:
        with st.chat_message("user"):
            st.markdown(msg.content or "")
        return

    # Assistant + tool messages render inside a notebook card.
    st.markdown('<div class="notebook-card">', unsafe_allow_html=True)
    try:
        if msg.role == MessageRole.assistant:
            with st.chat_message("assistant"):
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        icon = "✅" if tc.result_summary else "🔧"
                        meta = f" · r{round_num}" if round_num else ""
                        if row_count is not None:
                            meta += f" · {row_count:,} rows"
                        st.markdown(
                            f"""<div class="tool-call-badge">
                                <span>{icon}</span>
                                `{tc.tool}`{meta}
                            </div>""",
                            unsafe_allow_html=True,
                        )
                        if tc.result_summary:
                            st.caption(tc.result_summary)

                if msg.content:
                    parts = msg.content.split("```")
                    for i, part in enumerate(parts):
                        if i % 2 == 0:
                            if part.strip():
                                st.markdown(part)
                        else:
                            lines = part.split("\n", 1)
                            lang = lines[0].strip() if lines else ""
                            code = lines[1] if len(lines) > 1 else ""
                            st.code(code, language=lang or "text")

        elif msg.role == MessageRole.tool:
            if msg.content:
                try:
                    result = json.loads(msg.content)
                    if isinstance(result, dict) and "columns" in result:
                        df = pd.DataFrame(result.get("rows", []))
                        if not df.empty:
                            st.dataframe(df, width="stretch")
                            row_count = result.get("row_count", 0)
                            col_count = len(result.get("columns", []))
                            st.caption(result_caption(len(df), row_count, col_count))
                            try:
                                from query_desk.data.suggestions import has_pii

                                pii = has_pii([{"name": c} for c in df.columns])
                                if pii:
                                    pii_str = ", ".join(f"`{c}`" for c in pii)
                                    st.warning(
                                        f"🔒 PII columns in result: {pii_str}"
                                    )
                            except Exception:
                                pass
                        else:
                            row_count = result.get("row_count", 0)
                            col_count = len(result.get("columns", []))
                            st.info(f"Query returned 0 rows × {col_count} columns.")
                    elif isinstance(result, dict) and "chart_json" in result:
                        fig = pio.from_json(json.dumps(result["chart_json"]))
                        st.plotly_chart(fig, width="stretch", key=f"chart_{msg.id}")
                    elif isinstance(result, dict) and "error" in result:
                        st.error(f"❌ {result['error']}")
                    elif isinstance(result, dict) and "summary" in result:
                        st.info(result["summary"])
                    elif isinstance(result, dict) and "tables" in result:
                        for t in result["tables"]:
                            cols = ", ".join(f"{c['name']} ({c['type']})" for c in t.get("columns", []))
                            st.markdown(f"**{t['table']}** ({t.get('row_count', 0)} rows): `{cols}`")
                        st.caption(f"Connection: {result.get('connection', '?')}")
                    elif isinstance(result, dict) and "info" in result:
                        st.info(result["info"])
                    else:
                        with st.expander("Tool result", expanded=False):
                            st.json(result)
                except (json.JSONDecodeError, ValueError):
                    st.text(msg.content)
    finally:
        st.markdown('</div>', unsafe_allow_html=True)


def display_conversation(conv_id: str, store: ConversationStore):
    messages = store.get_messages(conv_id)
    row_counts = {}
    for msg in messages:
        if msg.role == MessageRole.tool and msg.tool_call_id and msg.content:
            try:
                result = json.loads(msg.content)
                if isinstance(result, dict) and isinstance(result.get("row_count"), int):
                    row_counts[msg.tool_call_id] = result["row_count"]
            except (json.JSONDecodeError, ValueError):
                pass
    round_nums = st.session_state.get("tool_call_rounds", {})
    for msg in messages:
        row_count = None
        if msg.tool_calls and len(msg.tool_calls) == 1:
            row_count = row_counts.get(msg.tool_calls[0].id)
        render_message(msg, store, round_num=round_nums.get(msg.id), row_count=row_count)


def add_user_message(conv_id: str, content: str, store: ConversationStore) -> Message:
    msg = Message(
        conversation_id=conv_id,
        role=MessageRole.user,
        content=content,
    )
    store.add_message(msg)
    return msg


def add_assistant_message(
    conv_id: str,
    content: str | None,
    tool_calls: list[ToolCall] | None = None,
    store: ConversationStore | None = None,
) -> Message:
    msg = Message(
        conversation_id=conv_id,
        role=MessageRole.assistant,
        content=content,
        tool_calls=tool_calls,
    )
    if store:
        store.add_message(msg)
    return msg


def add_tool_message(
    conv_id: str, content: str, store: ConversationStore, tool_call_id: str | None = None
) -> Message:
    msg = Message(
        conversation_id=conv_id,
        role=MessageRole.tool,
        content=content,
        tool_call_id=tool_call_id,
    )
    store.add_message(msg)
    return msg


def render_agent_cot_drawer(steps: list[dict[str, str]]):
    """Render intermediate ReAct execution & reasoning steps in a collapsible drawer."""
    if not steps:
        return
    with st.expander("🤖 Agent Reasoning & Tool Execution Steps", expanded=True):
        for idx, step in enumerate(steps, 1):
            status = step.get("status", "running")
            icon = "✅" if status == "done" else ("⏳" if status == "running" else "❌")
            title = step.get("title", f"Step {idx}")
            details = step.get("details", "")

            st.markdown(f"**{icon} Step {idx}: {title}**")
            if details:
                st.caption(details)
            if "sql" in step and step["sql"]:
                st.code(step["sql"], language="sql")


def render_supervised_banner(tool_name: str, params: dict, msg_id: str) -> tuple[str | None, bool]:
    """Render the Approve/Reject banner for a supervised plugin call.

    Returns ``(decision, always_allow)``. ``decision`` is ``"approve"``,
    ``"reject"``, or ``None`` if no button has been pressed yet.
    """
    param_preview = json.dumps(params, default=str)[:160]
    st.markdown(
        f"""<div class="supervised-action-banner">
            <div class="banner-meta">
                <strong>⚡ Supervised action:</strong>
                <code>{tool_name}</code>
                <span style="color:var(--text-muted);">· params: {param_preview}</span>
            </div>
        </div>""",
        unsafe_allow_html=True,
    )
    decision: str | None = None
    c1, c2, c3 = st.columns([1, 1, 3])
    with c1:
        if st.button("✅ Approve", key=f"supervised_approve_{msg_id}"):
            decision = "approve"
    with c2:
        if st.button("❌ Reject", key=f"supervised_reject_{msg_id}"):
            decision = "reject"
    with c3:
        always = st.checkbox(
            "Always allow this plugin for this conversation",
            key=f"supervised_always_{msg_id}",
            help="Future calls to this plugin will run without confirmation.",
        )
    return decision, bool(always)


from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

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


def render_message(msg: Message, store: ConversationStore):
    if msg.role == MessageRole.user:
        with st.chat_message("user"):
            st.markdown(msg.content or "")

    elif msg.role == MessageRole.assistant:
        with st.chat_message("assistant"):
            if msg.tool_calls:
                for tc in msg.tool_calls:
                    icon = "✅" if tc.result_summary else "🔧"
                    st.markdown(
                        f"""<div class="tool-call-badge">
                            <span>{icon}</span>
                            `{tc.tool}`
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
                        st.dataframe(df, use_container_width=True)
                        row_count = result.get('row_count', 0)
                        col_count = len(result.get('columns', []))
                        st.caption(result_caption(len(df), row_count, col_count))
                        try:
                            from query_desk.data.suggestions import has_pii
                            pii = has_pii([{"name": c} for c in df.columns])
                            if pii:
                                st.warning(f"🔒 PII columns in result: {', '.join(f'`{c}`' for c in pii)}")
                        except Exception:
                            pass
                elif isinstance(result, dict) and "chart_json" in result:
                    fig = pio.from_json(json.dumps(result["chart_json"]))
                    st.plotly_chart(fig, use_container_width=True)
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


def display_conversation(conv_id: str, store: ConversationStore):
    messages = store.get_messages(conv_id)
    for msg in messages:
        render_message(msg, store)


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


def add_tool_message(conv_id: str, content: str, store: ConversationStore) -> Message:
    msg = Message(
        conversation_id=conv_id,
        role=MessageRole.tool,
        content=content,
    )
    store.add_message(msg)
    return msg

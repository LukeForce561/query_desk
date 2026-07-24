"""Context management for the agentic loop.

A5 — keep the LLM context within budget without losing the information most
relevant to the current user question.
"""

from __future__ import annotations

from typing import Any

from query_desk.models import Message, MessageRole

DEFAULT_SCHEMA_TABLE_BUDGET = 30
DEFAULT_MESSAGE_WINDOW = 20


def compress_schema(
    schema: list[dict[str, Any]], prompt: str | None, max_tables: int = DEFAULT_SCHEMA_TABLE_BUDGET
) -> list[dict[str, Any]]:
    """Return a relevance-ranked subset of schema tables for the current prompt.

    Tables whose names or columns overlap with the user's prompt are ranked
    higher. If the schema already fits within the budget it is returned as-is.
    """
    if not prompt or len(schema) <= max_tables:
        return schema

    prompt_tokens = set(prompt.lower().split())

    def score(entry: dict[str, Any]) -> int:
        table = entry.get("table", "").lower()
        cols = " ".join(c.get("name", "").lower() for c in entry.get("columns", []))
        fks = " ".join(
            f"{fk.get('referred_table', '')} {' '.join(fk.get('referred_columns', []))}"
            for fk in entry.get("foreign_keys", [])
        )
        text = f"{table} {cols} {fks}"
        tokens = set(text.split())
        return len(tokens & prompt_tokens)

    scored = sorted([(score(e), e) for e in schema], key=lambda x: x[0], reverse=True)
    return [e for _, e in scored[:max_tables]]


def schema_summary_line(schema: list[dict[str, Any]]) -> str:
    """One-line summary of the full schema for the compressed-out tables."""
    names = [e.get("table", "?") for e in schema]
    return f"({len(names)} tables total; showing most relevant {DEFAULT_SCHEMA_TABLE_BUDGET})"


def truncate_messages(messages: list[Message], window: int = DEFAULT_MESSAGE_WINDOW) -> list[Message]:
    """Return the most recent `window` messages, plus a note if older context was dropped.

    This is a lightweight substitute for full LLM-based summarization. It keeps
    the recent turns intact (where tool calls and their results live) and only
    drops the oldest messages.
    """
    if len(messages) <= window:
        return messages
    kept = messages[-window:]
    dropped = len(messages) - window
    # Prepend a neutral user note so the model knows earlier context exists.
    # It must be a Message object, not a dict, because callers iterate over
    # attributes like ``.role`` and ``.tool_calls``.
    note = Message(
        role=MessageRole.user,
        conversation_id=kept[0].conversation_id if kept else "",
        content=f"[Earlier conversation: {dropped} previous messages were summarized out. Use query history if needed.]",
    )
    kept.insert(0, note)
    return kept


def describe_federated_views(views_info: list[dict[str, Any]]) -> str:
    """Render a compact description of registered federated views for the LLM.

    `views_info` items are dictionaries with keys: name, columns (list),
    platform, source_query, row_count.

    Returns an empty string if no views are present.
    """
    if not views_info:
        return ""
    lines = ["Federated views (from non-SQL platforms; queryable via run_sql on _local):"]
    for v in views_info:
        cols = ", ".join(v.get("columns", [])[:8])
        if len(v.get("columns", [])) > 8:
            cols += ", ..."
        lines.append(
            f"- {v['name']}  ({v.get('row_count', 0):,} rows · platform={v.get('platform')})\n"
            f"  columns: {cols}"
        )
    return "\n".join(lines)

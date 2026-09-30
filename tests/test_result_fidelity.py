"""Result fidelity: the UI-facing frame must keep ALL rows while the
LLM-facing preview payload stays capped at 50.

Uses an in-memory SQLite engine registered on SQLExecutor — no external DB.
"""
from __future__ import annotations

import pandas as pd
import pytest

from query_desk.tools.agent_router import AgentRouter, resolve_result_frame
from query_desk.tools.sql_executor import SQLExecutor

N_ROWS = 200
PREVIEW_CAP = 50


@pytest.fixture()
def router() -> AgentRouter:
    ex = SQLExecutor()
    ex.register_engine("mem", ":memory:", "sqlite")
    df = pd.DataFrame({"n": range(N_ROWS), "label": [f"row{i}" for i in range(N_ROWS)]})
    df.to_sql("items", ex._engines["mem"], index=False, if_exists="replace")
    small = pd.DataFrame({"n": range(30)})
    small.to_sql("small", ex._engines["mem"], index=False, if_exists="replace")
    return AgentRouter(ex)


def _run_sql(router: AgentRouter, sql: str) -> dict:
    result = router.execute_tool("run_sql", {"connection": "mem", "sql": sql})
    assert result["success"], result.get("error")
    return result


def test_full_frame_has_all_rows(router):
    """Consumer frame (what feeds the table/CSV/charts) keeps every row."""
    result = _run_sql(router, "SELECT * FROM items")
    full = resolve_result_frame(result, router.get_results())
    assert len(full) == N_ROWS
    assert list(full.columns) == ["n", "label"]


def test_preview_payload_capped_at_50(router):
    """The LLM/history preview stays capped even for a 200-row result."""
    result = _run_sql(router, "SELECT * FROM items")
    assert len(result["rows"]) == PREVIEW_CAP
    # Fallback path (no full df) rebuilds from the preview — still capped.
    assert len(resolve_result_frame(result)) == PREVIEW_CAP


def test_row_count_matches_real_frame(router):
    result = _run_sql(router, "SELECT * FROM items")
    full = resolve_result_frame(result, router.get_results())
    assert result["row_count"] == N_ROWS
    assert result["row_count"] == len(full)


def test_snapshot_does_not_leak_between_conversations(router):
    """A frame snapshotted for conv A must not change when conv B runs."""
    conv_a: dict[str, pd.DataFrame] = {}
    conv_b: dict[str, pd.DataFrame] = {}

    res_a = _run_sql(router, "SELECT * FROM items")  # 200 rows -> preview 50
    conv_a["A"] = resolve_result_frame(res_a, router.get_results())

    res_b = _run_sql(router, "SELECT * FROM small")  # 30 rows -> preview 30
    conv_b["B"] = resolve_result_frame(res_b, router.get_results())

    assert len(conv_a["A"]) == N_ROWS
    assert len(conv_b["B"]) == 30
    # A's stored frame is an independent snapshot, untouched by B's run.
    assert list(conv_a["A"].columns) == ["n", "label"]


def test_get_results_is_the_full_frame(router):
    _run_sql(router, "SELECT * FROM items")
    stored = router.get_results()
    assert stored is not None
    assert len(stored) == N_ROWS
    assert router.get_last_sql() == "SELECT * FROM items"
    router.clear_results()
    assert router.get_results() is None


def test_failed_query_returns_error(router):
    result = router.execute_tool("run_sql", {"connection": "mem", "sql": "SELECT * FROM nope"})
    assert result["success"] is False
    assert "error" in result


# ---------------------------------------------------------------------------
# Consumer-boundary tests: the bug lived in query_desk/app.py's 3 consumers
# (and ui/chat.py's history caption), which rebuilt the UI frame from the
# 50-row preview. These tests drive the ACTUAL consumer functions so they
# fail when that consumer wiring is reverted to the old preview-based code.
# ---------------------------------------------------------------------------

import json  # noqa: E402

import streamlit as st  # noqa: E402

from query_desk.db import ConversationStore  # noqa: E402
from query_desk.models import Connection, Message, MessageRole  # noqa: E402

CAPTION_TRUNCATED = f"{PREVIEW_CAP:,} of {N_ROWS:,} rows shown — preview × 2 columns"
CAPTION_FULL = f"{N_ROWS:,} rows × 2 columns"


def _reset_session_state() -> None:
    """Plain dict assignment on st.session_state works outside a Streamlit
    runtime (verified on 1.64: warns, but round-trips correctly)."""
    st.session_state.last_df_by_conv = {}
    st.session_state.last_sql_by_conv = {}
    st.session_state.query_history = {}


def _store(tmp_path) -> ConversationStore:
    return ConversationStore(db_path=str(tmp_path / "store.duckdb"))


def test_exec_tool_keeps_full_frame_for_ui(router, tmp_path):
    """app._exec_tool must snapshot the FULL frame for the UI while the
    LLM/history payload stays capped at 50 rows."""
    from query_desk import app as app_mod

    store = _store(tmp_path)
    # messages.conversation_id has an FK to conversations(id), so the
    # conversation must exist (B-1's placeholder "conv1" would violate it).
    conv = store.create_conversation()
    _reset_session_state()

    result = app_mod._exec_tool(
        "run_sql", {"connection": "mem", "sql": "SELECT * FROM items"},
        router, conv.id, store,
    )
    assert result["success"], result.get("error")
    # The bug: consumer rebuilt from result["rows"] -> only 50 rows stored.
    assert len(st.session_state.last_df_by_conv[conv.id]) == N_ROWS
    # LLM-facing preview must stay capped.
    assert len(result["rows"]) == PREVIEW_CAP


def test_sql_editor_keeps_full_frame_after_clear_results(router, tmp_path, monkeypatch):
    """app._execute_sql_editor clears router results, then rebuilds the frame.
    Independent copy of the bug — must read get_results(), not the preview."""
    from query_desk import app as app_mod

    store = _store(tmp_path)
    conv = store.create_conversation()
    _reset_session_state()
    st.session_state.store = store
    st.session_state.agent_router = router
    monkeypatch.setattr(st, "toast", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(st, "rerun", lambda *a, **k: None, raising=False)

    app_mod._execute_sql_editor("mem", "SELECT * FROM items", conv.id)

    assert len(st.session_state.last_df_by_conv[conv.id]) == N_ROWS


def test_handle_command_sql_keeps_full_frame(router, tmp_path):
    """app._handle_command('/sql ...') — the third consumer, with its own
    clear_results() + preview-rebuild copy of the bug."""
    from query_desk import app as app_mod

    store = _store(tmp_path)
    conv = store.create_conversation()
    store.add_connection(
        Connection(name="mem", dialect="sqlite", connection_string="sqlite:///:memory:")
    )
    _reset_session_state()
    st.session_state.agent_router = router

    app_mod._handle_command("/sql SELECT * FROM items", conv.id, store)

    assert len(st.session_state.last_df_by_conv[conv.id]) == N_ROWS


def test_history_caption_honest_about_preview(tmp_path, monkeypatch):
    """ui/chat.py replay must not claim 200 rows while drawing only the
    50-row preview stored in history."""
    from query_desk.ui import chat as chat_mod

    store = _store(tmp_path)
    conv = store.create_conversation()
    captions: list[str] = []
    monkeypatch.setattr(st, "caption", lambda text, *a, **k: captions.append(str(text)), raising=False)

    preview_rows = [[i, f"r{i}"] for i in range(PREVIEW_CAP)]
    result = {"success": True, "rows": preview_rows, "columns": ["n", "label"], "row_count": N_ROWS}
    msg = Message(conversation_id=conv.id, role=MessageRole.tool, content=json.dumps(result))
    chat_mod.render_message(msg, store)

    assert captions == [CAPTION_TRUNCATED]


def test_result_caption_full_display_unchanged_wording():
    """When every row is displayed the caption keeps the original wording."""
    from query_desk.ui.chat import result_caption

    assert result_caption(40, 40, 2) == "40 rows × 2 columns"
    assert result_caption(N_ROWS, N_ROWS, 2) == CAPTION_FULL


def test_result_caption_flags_preview_truncation():
    from query_desk.ui.chat import result_caption

    assert result_caption(PREVIEW_CAP, N_ROWS, 2) == CAPTION_TRUNCATED

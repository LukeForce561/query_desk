"""Visual query builder view (placeholder).

The canvas-first branch referenced ``render_query_builder`` from
``query_desk.app`` but the module itself was never committed (likely lost
with uncommitted work). This stub keeps the app importable and the Builder
nav entry honest until the view is rebuilt — planned as part of the
React + FastAPI migration, where a canvas-style builder belongs.
"""

from __future__ import annotations

import streamlit as st


def render_query_builder(store, executor, conversation_id) -> None:
    st.info(
        "Visual query builder is being rebuilt in the React frontend. "
        "Use Chat to query in natural language, or Tables to browse schema."
    )

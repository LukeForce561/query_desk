"""ERD diagram view (placeholder).

Referenced by ``query_desk.app`` on the canvas-first branch but never
committed (likely lost with uncommitted work). Stub keeps the app
importable; the real ERD belongs in the React frontend migration.
"""

from __future__ import annotations

import streamlit as st


def render_erd_diagram(store, executor) -> None:
    st.info(
        "ERD diagram is being rebuilt in the React frontend. "
        "Use Tables to browse schema and relationships meanwhile."
    )

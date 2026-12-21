"""Job log inspector view (placeholder).

Referenced by ``query_desk.app`` on the canvas-first branch but never
committed (likely lost with uncommitted work). Stub keeps the app
importable; job run history remains available via the scheduler store.
"""

from __future__ import annotations

import streamlit as st


def render_job_log_inspector(store) -> None:
    st.info("Job log inspector is being rebuilt in the React frontend.")

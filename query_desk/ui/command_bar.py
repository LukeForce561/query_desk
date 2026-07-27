"""Floating bottom AI command console.

Streamlit allows only one ``st.chat_input`` per page. This module hosts
that input inside a glassmorphic wrapper so it appears pinned to the
bottom of the canvas regardless of which view is active.

Public surface:
    render_floating_command_bar() -> str | None

The orchestrator wires the returned value into ``handle_prompt``.
"""
from __future__ import annotations

import streamlit as st


def render_floating_command_bar() -> str | None:
    """Render the floating prompt console. Returns the user's text or None."""
    st.markdown('<div class="floating-command-bar">', unsafe_allow_html=True)
    prompt = st.chat_input(
        "Ask QueryDesk to transform, filter, or visualize your data...",
        key="floating_ai_input",
    )
    st.markdown('</div>', unsafe_allow_html=True)
    return prompt
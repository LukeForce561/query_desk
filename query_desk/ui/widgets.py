from __future__ import annotations

import streamlit as st


def segmented_control(options: list[str], *, key: str, default: str | None = None) -> str:
    assert options, "segmented_control needs >=1 option"
    state_key = f"_seg_{key}"
    if state_key not in st.session_state:
        st.session_state[state_key] = default or options[0]
    current = st.session_state[state_key]
    cols = st.columns(len(options))
    for i, opt in enumerate(options):
        with cols[i]:
            if st.button(
                opt,
                key=f"{key}_seg_{i}",
                use_container_width=True,
                type="primary" if opt == current else "secondary",
            ):
                if st.session_state[state_key] != opt:
                    st.session_state[state_key] = opt
                    st.rerun()
    return st.session_state[state_key]


def action_drawer(row_key: str, actions: list[tuple[str, str]]) -> str | None:
    state_key = f"_drawer_{row_key}"
    if st.button("⋯", key=f"drawer_btn_{row_key}", help="Actions"):
        st.session_state[state_key] = not st.session_state.get(state_key, False)
        st.rerun()
    clicked = None
    if st.session_state.get(state_key):
        bcols = st.columns(len(actions))
        for i, (glyph, label) in enumerate(actions):
            with bcols[i]:
                if st.button(glyph, key=f"drawer_act_{row_key}_{i}", help=label):
                    clicked = label
                    st.session_state[state_key] = False
                    st.rerun()
    return clicked


def bulk_toolbar(selected: list[str], *, key: str = "conv_bulk") -> str | None:
    if not selected:
        return None
    st.markdown(
        f"<div class='bulk-bar'>📝 <b>{len(selected)}</b> selected</div>",
        unsafe_allow_html=True,
    )
    cols = st.columns(4)
    action = None
    with cols[0]:
        if st.button("📥 Archive", key=f"{key}_archive", use_container_width=True):
            action = "archive"
    with cols[1]:
        if st.button("🗑 Delete", key=f"{key}_delete", use_container_width=True):
            action = "delete"
    with cols[2]:
        if st.button("📁 Move", key=f"{key}_move", use_container_width=True):
            action = "move"
    with cols[3]:
        if st.button("✕ Clear", key=f"{key}_clear", use_container_width=True):
            action = "clear"
    return action

from __future__ import annotations

import json
import plotly.io as pio
import streamlit as st

from query_desk.ui.buttons import danger, secondary, primary


def render_dashboard_grid(conv_id: str | None, store):
    """Render an interactive multi-tile BI dashboard grid."""
    st.markdown("### 📊 Interactive BI Dashboard Grid")

    if not conv_id:
        # If no active conversation, show all pinned charts across conversations
        pinned_items = store.list_all_charts(limit=50)
    else:
        pinned_items = store.list_charts(conv_id)

    if not pinned_items:
        st.info("No widgets pinned to the dashboard yet. Execute a query in the Chat Workspace and click '📌 Pin to Gallery' on any chart result.")
        return

    # Dashboard Control Bar
    ctrl_col1, ctrl_col2, ctrl_col3 = st.columns([5, 3, 2])
    with ctrl_col1:
        st.caption(f"{len(pinned_items)} Interactive Widgets Pinned to Canvas")
    with ctrl_col2:
        cols_count = st.selectbox("Grid Layout Columns", [1, 2, 3], index=1, key="dash_cols_opt")
    with ctrl_col3:
        if secondary("🔄 Refresh Canvas", key="dash_refresh_btn"):
            st.rerun()

    st.markdown("---")

    # Render Responsive Grid Tiles
    grid_cols = st.columns(cols_count)

    for idx, item in enumerate(pinned_items):
        col_idx = idx % cols_count
        with grid_cols[col_idx]:
            with st.container(border=True):
                # Widget Header
                st.markdown(f"#### {item.title or 'Untitled Widget'}")
                
                # Widget Content based on widget_type
                if item.widget_type == "kpi":
                    st.metric(
                        label=item.title or "Metric",
                        value=item.metric_value or "-",
                        delta=item.metric_delta,
                    )
                elif item.plotly_json:
                    try:
                        fig = pio.from_json(item.plotly_json)
                        st.plotly_chart(fig, use_container_width=True, key=f"dash_fig_{item.id}_{idx}")
                    except Exception as exc:
                        st.error(f"Error rendering chart: {exc}")

                # Source SQL Expander
                if item.source_sql:
                    with st.expander("Source SQL Query"):
                        st.code(item.source_sql, language="sql")

                # Action Controls
                act_col1, act_col2 = st.columns([4, 2])
                with act_col2:
                    if danger("Remove", key=f"dash_del_{item.id}", help="Remove widget from dashboard"):
                        store.delete_chart(item.id)
                        st.toast("Widget removed.", icon="🗑️")
                        st.rerun()

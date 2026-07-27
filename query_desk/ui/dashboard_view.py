from __future__ import annotations

import json
import plotly.io as pio
import streamlit as st

from query_desk.ui.buttons import danger, secondary, primary


def _build_standalone_html(pinned_items: list) -> str:
    """Generate a self-contained, standalone dark-mode HTML dashboard file."""
    chart_divs = []
    for idx, item in enumerate(pinned_items):
        if item.plotly_json:
            fig = pio.from_json(item.plotly_json)
            div_html = pio.to_html(fig, full_html=False, include_plotlyjs=False)
            chart_divs.append(f"""
            <div class="card">
                <h3>{item.title or f'Widget #{idx+1}'}</h3>
                {div_html}
                <details>
                    <summary>Source SQL</summary>
                    <pre><code>{item.source_sql or 'N/A'}</code></pre>
                </details>
            </div>
            """)
        elif item.widget_type == "kpi":
            chart_divs.append(f"""
            <div class="card kpi-card">
                <h3>{item.title or 'Metric'}</h3>
                <div class="kpi-value">{item.metric_value or '-'}</div>
            </div>
            """)

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>QueryDesk Dashboard Export</title>
    <script src="https://cdn.plot.ly/plotly-latest.min.js"></script>
    <style>
        body {{
            background-color: #080b14;
            color: #e8ecf6;
            font-family: 'Inter', system-ui, sans-serif;
            margin: 0;
            padding: 24px;
        }}
        h1 {{
            color: #6366f1;
            margin-bottom: 24px;
        }}
        .grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(450px, 1fr));
            gap: 20px;
        }}
        .card {{
            background-color: #0b0f1a;
            border: 1px solid #283044;
            border-radius: 8px;
            padding: 16px;
            box-shadow: 0 4px 12px rgba(0,0,0,0.3);
        }}
        .card h3 {{
            margin-top: 0;
            color: #f8fafc;
        }}
        details {{
            margin-top: 12px;
            font-size: 12px;
            color: #9ba3b8;
        }}
        pre {{
            background: #121826;
            padding: 8px;
            border-radius: 4px;
            overflow-x: auto;
        }}
        .kpi-value {{
            font-size: 32px;
            font-weight: 700;
            color: #3ecf8e;
            margin-top: 12px;
        }}
    </style>
</head>
<body>
    <h1>◈ QueryDesk Interactive Dashboard</h1>
    <div class="grid">
        {"".join(chart_divs)}
    </div>
</body>
</html>
"""
    return html_content


def render_dashboard_grid(conv_id: str | None, store):
    """Render an interactive multi-tile BI dashboard grid with filters & HTML export."""
    st.markdown("### 📊 Interactive BI Dashboard Grid")

    if not conv_id:
        pinned_items = store.list_all_charts(limit=50)
    else:
        pinned_items = store.list_charts(conv_id)

    if not pinned_items:
        st.info("No widgets pinned to the dashboard yet. Execute a query in Chat or Visual Query Builder and click '📌 Pin to Dashboard'.")
        return

    # Filter & Control Slicing Bar
    ctrl_col1, ctrl_col2, ctrl_col3, ctrl_col4 = st.columns([3, 2, 2, 3])
    with ctrl_col1:
        search_filter = st.text_input("🔍 Search Widgets", key="dash_search", placeholder="Filter by title...")
    with ctrl_col2:
        type_filter = st.selectbox("Widget Type", ["All", "chart", "kpi"], key="dash_type_filter")
    with ctrl_col3:
        cols_count = st.selectbox("Grid Layout", [1, 2, 3], index=1, key="dash_cols_opt")
    with ctrl_col4:
        html_data = _build_standalone_html(pinned_items)
        st.download_button(
            "📤 Export HTML Report",
            data=html_data.encode("utf-8"),
            file_name="querydesk_dashboard_report.html",
            mime="text/html",
            key="dash_export_html_btn",
        )

    # Filter items
    filtered_items = pinned_items
    if search_filter and search_filter.strip():
        term = search_filter.strip().lower()
        filtered_items = [i for i in filtered_items if term in (i.title or "").lower()]
    if type_filter != "All":
        filtered_items = [i for i in filtered_items if i.widget_type == type_filter]

    st.caption(f"Showing {len(filtered_items)} of {len(pinned_items)} Widgets")
    st.markdown("---")

    if not filtered_items:
        st.warning("No widgets match the current filter criteria.")
        return

    # Render Responsive Grid Tiles
    grid_cols = st.columns(cols_count)

    for idx, item in enumerate(filtered_items):
        col_idx = idx % cols_count
        with grid_cols[col_idx]:
            with st.container(border=True):
                st.markdown(f"#### {item.title or 'Untitled Widget'}")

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

                if item.source_sql:
                    with st.expander("Source SQL Query"):
                        st.code(item.source_sql, language="sql")

                act_col1, act_col2 = st.columns([4, 2])
                with act_col2:
                    if danger("Remove", key=f"dash_del_{item.id}", help="Remove widget from dashboard"):
                        store.delete_chart(item.id)
                        st.toast("Widget removed.", icon="🗑️")
                        st.rerun()

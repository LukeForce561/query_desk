from __future__ import annotations

import streamlit as st
import pandas as pd

from query_desk.data.suggestions import has_pii
from query_desk.ui.buttons import secondary, icon as icon_button


def render_table_browser(store, executor):
    """Render an interactive, paginated data table browser view."""
    st.markdown("### 🗃️ Data Table Browser")

    connections = store.list_connections()
    conn_names = ["_local"] + [c.name for c in connections if c.is_active]

    c1, c2, c3, c4 = st.columns([2, 3, 3, 2])
    with c1:
        selected_conn = st.selectbox("Connection", conn_names, key="tb_conn")

    # Discover tables for selected connection
    tables = []
    try:
        if hasattr(executor, "list_tables"):
            tables = executor.list_tables(selected_conn)
        elif selected_conn in executor.list_engines():
            engine = executor.get_engine(selected_conn)
            if engine:
                with engine.connect() as conn:
                    if engine.dialect.name == "duckdb":
                        res = conn.execute("SHOW TABLES").fetchall()
                        tables = [r[0] for r in res]
                    else:
                        from sqlalchemy import inspect
                        tables = inspect(engine).get_table_names()
    except Exception as exc:
        st.warning(f"Unable to list tables: {exc}")

    if not tables:
        st.info("No tables available in selected connection. Load a sample dataset or query file in the sidebar.")
        return

    with c2:
        selected_table = st.selectbox("Select Table", tables, key="tb_table")

    with c3:
        search_query = st.text_input("🔍 Search rows", key="tb_search", placeholder="Type keyword...")

    with c4:
        page_size = st.selectbox("Rows per page", [10, 25, 50, 100], index=1, key="tb_ps")

    page = st.session_state.get("tb_page", 1)

    try:
        res = executor.get_paginated_rows(
            conn_name=selected_conn,
            table_name=selected_table,
            page=page,
            page_size=page_size,
            search_term=search_query,
        )
    except Exception as exc:
        st.error(f"Error reading table '{selected_table}': {exc}")
        return

    df: pd.DataFrame = res["df"]

    # Check for PII columns
    if not df.empty:
        pii_cols = has_pii([{"name": col} for col in df.columns])
        if pii_cols:
            st.warning(f"🔒 PII Columns Detected: {', '.join(f'`{c}`' for c in pii_cols)}")

    # Main Data Frame View
    st.dataframe(df, use_container_width=True, height=420)

    # Control / Pagination Bar
    p_col1, p_col2, p_col3 = st.columns([4, 4, 4])
    with p_col1:
        st.caption(f"Showing page {res['page']} of {res['total_pages']} ({res['total_rows']:,} rows total)")

    with p_col2:
        b1, b2, b3 = st.columns([2, 3, 2])
        with b1:
            if secondary("Previous", key="tb_prev", disabled=(page <= 1)):
                st.session_state.tb_page = page - 1
                st.rerun()
        with b2:
            st.caption(f"Page {page} / {res['total_pages']}")
        with b3:
            if secondary("Next", key="tb_next", disabled=(page >= res["total_pages"])):
                st.session_state.tb_page = page + 1
                st.rerun()

    with p_col3:
        if not df.empty:
            csv_bytes = df.to_csv(index=False).encode("utf-8")
            st.download_button(
                "📥 Export Page CSV",
                data=csv_bytes,
                file_name=f"{selected_table}_p{page}.csv",
                mime="text/csv",
                key="tb_download_csv",
            )

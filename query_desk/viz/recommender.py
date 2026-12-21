from __future__ import annotations

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go


def infer_types(df: pd.DataFrame) -> dict[str, str]:
    types = {}
    for col in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[col]):
            types[col] = "datetime"
        elif pd.api.types.is_numeric_dtype(df[col]):
            types[col] = "numeric"
        elif pd.api.types.is_categorical_dtype(df[col]) or df[col].nunique() < 20:
            types[col] = "categorical"
        else:
            types[col] = "string"
    return types


def recommend_chart(df: pd.DataFrame, template: str = "plotly_dark") -> go.Figure | None:
    if df.empty or len(df.columns) < 1:
        return None

    types = infer_types(df)
    numeric_cols = [c for c, t in types.items() if t == "numeric"]
    temporal_cols = [c for c, t in types.items() if t == "datetime"]
    categorical_cols = [c for c, t in types.items() if t == "categorical"]
    string_cols = [c for c, t in types.items() if t == "string"]

    if temporal_cols and numeric_cols:
        return px.line(df, x=temporal_cols[0], y=numeric_cols[0], template=template).update_layout(
            margin=dict(l=20, r=20, t=30, b=20),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f8fafc"),
        )

    if categorical_cols and numeric_cols:
        cat_col = categorical_cols[0]
        if df[cat_col].nunique() <= 6:
            return px.pie(
                df, names=cat_col, values=numeric_cols[0], template=template
            ).update_layout(
                margin=dict(l=20, r=20, t=30, b=20),
                paper_bgcolor="rgba(0,0,0,0)",
                font=dict(color="#f8fafc"),
            )
        return px.bar(df, x=cat_col, y=numeric_cols[0], template=template).update_layout(
            margin=dict(l=20, r=20, t=30, b=20),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f8fafc"),
        )

    if len(numeric_cols) >= 2:
        return px.scatter(
            df, x=numeric_cols[0], y=numeric_cols[1], template=template
        ).update_layout(
            margin=dict(l=20, r=20, t=30, b=20),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f8fafc"),
        )

    # Task ⑦ fix 1: string+numeric → bar sits BEFORE the 1-numeric
    # histogram fallback (it used to be after — dead code, since a
    # high-cardinality string + 1 numeric always hit histogram first).
    # The temporal / categorical / multi-numeric branches above still
    # keep priority.
    if string_cols and numeric_cols:
        return px.bar(df, x=string_cols[0], y=numeric_cols[0], template=template).update_layout(
            margin=dict(l=20, r=20, t=30, b=20),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f8fafc"),
        )

    if len(numeric_cols) == 1:
        return px.histogram(df, x=numeric_cols[0], template=template).update_layout(
            margin=dict(l=20, r=20, t=30, b=20),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f8fafc"),
        )

    return None


def render_chart(
    df: pd.DataFrame, chart_type: str, template: str = "plotly_dark"
) -> go.Figure | None:
    types = infer_types(df)
    numeric_cols = [c for c, t in types.items() if t == "numeric"]
    temporal_cols = [c for c, t in types.items() if t == "datetime"]
    categorical_cols = [c for c, t in types.items() if t == "categorical"]

    if chart_type == "line" and temporal_cols and numeric_cols:
        return px.line(df, x=temporal_cols[0], y=numeric_cols[0], template=template)
    elif chart_type == "bar" and categorical_cols and numeric_cols:
        return px.bar(df, x=categorical_cols[0], y=numeric_cols[0], template=template)
    elif chart_type == "scatter" and len(numeric_cols) >= 2:
        return px.scatter(df, x=numeric_cols[0], y=numeric_cols[1], template=template)
    elif chart_type == "histogram" and numeric_cols:
        return px.histogram(df, x=numeric_cols[0], template=template)
    elif chart_type == "pie" and categorical_cols and numeric_cols:
        return px.pie(df, names=categorical_cols[0], values=numeric_cols[0], template=template)
    elif chart_type == "heatmap" and len(numeric_cols) >= 2:
        corr = df[numeric_cols].corr()
        return px.imshow(corr, text_auto=True, template=template)
    return None

"""Flexible chart builder/editor.

B2 — lets users pick columns, aggregation, title, axis labels, and chart type
instead of relying on the heuristic first-of-type selection in recommender.py.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from query_desk.viz.recommender import infer_types

TEMPLATE = "plotly_dark"


class ChartConfig:
    """User-controlled chart configuration."""

    def __init__(
        self,
        chart_type: str = "auto",
        x: str | None = None,
        y: str | None = None,
        color: str | None = None,
        size: str | None = None,
        agg: str = "none",  # none, sum, avg, count, min, max
        title: str | None = None,
        xlabel: str | None = None,
        ylabel: str | None = None,
    ):
        self.chart_type = chart_type
        self.x = x
        self.y = y
        self.color = color
        self.size = size
        self.agg = agg.lower()
        self.title = title
        self.xlabel = xlabel
        self.ylabel = ylabel

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "ChartConfig":
        if not d:
            return cls()
        return cls(**{k: v for k, v in d.items() if k in cls.__init__.__code__.co_varnames})

    def to_dict(self) -> dict[str, Any]:
        return {
            "chart_type": self.chart_type,
            "x": self.x,
            "y": self.y,
            "color": self.color,
            "size": self.size,
            "agg": self.agg,
            "title": self.title,
            "xlabel": self.xlabel,
            "ylabel": self.ylabel,
        }


def _apply_aggregation(df: pd.DataFrame, x: str | None, y: str | None, agg: str) -> pd.DataFrame:
    """Aggregate y by x when an aggregation function is requested."""
    if agg == "none" or not x or not y or agg not in {"sum", "avg", "mean", "count", "min", "max"}:
        return df

    if agg == "avg":
        agg = "mean"

    grouped = df.groupby(x, as_index=False, observed=False)[y].agg(agg)
    # Preserve column name
    if grouped.columns[-1] != y:
        grouped = grouped.rename(columns={grouped.columns[-1]: y})
    return grouped


def _auto_chart_type(df: pd.DataFrame, cfg: ChartConfig) -> str:
    """Pick a chart type when the user leaves it on 'auto'."""
    types = infer_types(df)
    numeric_cols = [c for c, t in types.items() if t == "numeric"]
    temporal_cols = [c for c, t in types.items() if t == "datetime"]
    categorical_cols = [c for c, t in types.items() if t in {"categorical", "string"}]

    x = cfg.x
    y = cfg.y

    if x and y:
        x_type = types.get(x, "string")
        y_type = types.get(y, "string")
        if x_type == "datetime" and y_type == "numeric":
            return "line"
        if x_type in {"categorical", "string"} and y_type == "numeric":
            if df[x].nunique() <= 6:
                return "pie"
            return "bar"
        if x_type == "numeric" and y_type == "numeric":
            return "scatter"

    if temporal_cols and numeric_cols:
        return "line"
    if categorical_cols and numeric_cols:
        if df[categorical_cols[0]].nunique() <= 6:
            return "pie"
        return "bar"
    if len(numeric_cols) >= 2:
        return "scatter"
    if numeric_cols:
        return "histogram"
    return "bar"


def build_chart(
    df: pd.DataFrame, cfg: ChartConfig | dict[str, Any] | None = None
) -> go.Figure | None:
    """Build a Plotly figure from a DataFrame and a ChartConfig."""
    if df.empty or len(df.columns) < 1:
        return None

    if isinstance(cfg, dict):
        cfg = ChartConfig.from_dict(cfg)
    elif cfg is None:
        cfg = ChartConfig()

    types = infer_types(df)
    numeric_cols = [c for c, t in types.items() if t == "numeric"]
    temporal_cols = [c for c, t in types.items() if t == "datetime"]
    categorical_cols = [c for c, t in types.items() if t in {"categorical", "string"}]

    chart_type = cfg.chart_type
    if chart_type == "auto":
        chart_type = _auto_chart_type(df, cfg)
        cfg.chart_type = chart_type

    # Resolve x and y if not explicitly set
    x = cfg.x
    y = cfg.y
    if not x and not y:
        if temporal_cols and numeric_cols:
            x, y = temporal_cols[0], numeric_cols[0]
        elif categorical_cols and numeric_cols:
            x, y = categorical_cols[0], numeric_cols[0]
        elif len(numeric_cols) >= 2:
            x, y = numeric_cols[0], numeric_cols[1]
        elif numeric_cols:
            x = numeric_cols[0]
    elif not x and y:
        # e.g. histogram of y
        x = y
        y = None
    elif x and not y:
        if types.get(x) == "numeric":
            # histogram of x
            y = None
        elif numeric_cols:
            y = numeric_cols[0]

    # Aggregate if requested
    plot_df = _apply_aggregation(df, x, y, cfg.agg) if cfg.agg != "none" else df

    fig: go.Figure | None = None
    try:
        if chart_type == "line":
            fig = px.line(plot_df, x=x, y=y, color=cfg.color, template=TEMPLATE)
        elif chart_type == "bar":
            fig = px.bar(plot_df, x=x, y=y, color=cfg.color, template=TEMPLATE)
        elif chart_type == "pie":
            fig = px.pie(plot_df, names=x, values=y, template=TEMPLATE)
        elif chart_type == "scatter":
            fig = px.scatter(plot_df, x=x, y=y, color=cfg.color, size=cfg.size, template=TEMPLATE)
        elif chart_type == "histogram":
            fig = px.histogram(plot_df, x=x, template=TEMPLATE)
        elif chart_type == "heatmap":
            if y and x:
                # Pivot heatmap if both axes are categorical-ish and a numeric value exists
                value_col = cfg.size or numeric_cols[0] if numeric_cols else None
                if value_col and plot_df[x].nunique() * plot_df[y].nunique() <= 200:
                    pivot = plot_df.pivot_table(
                        index=y, columns=x, values=value_col, aggfunc="mean"
                    )
                    fig = px.imshow(pivot, text_auto=True, template=TEMPLATE, aspect="auto")
                else:
                    corr = plot_df[numeric_cols].corr() if numeric_cols else pd.DataFrame()
                    if not corr.empty:
                        fig = px.imshow(corr, text_auto=True, template=TEMPLATE)
            else:
                corr = plot_df[numeric_cols].corr() if numeric_cols else pd.DataFrame()
                if not corr.empty:
                    fig = px.imshow(corr, text_auto=True, template=TEMPLATE)
    except Exception:
        return None

    if fig is None:
        return None

    fig.update_layout(
        margin=dict(l=20, r=20, t=50, b=20),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#f8fafc"),
        title=dict(text=cfg.title or "", x=0.5, xanchor="center"),
    )
    if cfg.xlabel and fig.layout.xaxis is not None:
        fig.update_xaxes(title_text=cfg.xlabel)
    if cfg.ylabel and fig.layout.yaxis is not None:
        fig.update_yaxes(title_text=cfg.ylabel)
    return fig


def recommend_chart(df: pd.DataFrame) -> go.Figure | None:
    """Backward-compatible wrapper: build an auto-configured chart."""
    return build_chart(df, ChartConfig(chart_type="auto"))

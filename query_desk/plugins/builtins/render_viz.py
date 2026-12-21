"""Plugin: Render a custom visualization from a Plotly JSON spec.

Accepts a Plotly figure spec (data + layout) and renders it. Optionally
saves it to the chart gallery for the current conversation. This is the
escape hatch for visualizations beyond the built-in chart editor.
"""

from __future__ import annotations

import json
import uuid

import pandas as pd
from plotly.graph_objects import Figure

from query_desk.plugins import PluginContext

NAME = "render_viz"
DESCRIPTION = (
    "Render a custom visualization from a Plotly JSON spec (data + layout) "
    "and optionally save it to the chart gallery. Use this when the standard "
    "chart types are not enough — e.g. sankey, treemap, 3D scatter, or any "
    "Plotly-supported figure."
)

PARAMETERS_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "Title for the chart.",
        },
        "plotly_spec": {
            "type": "object",
            "description": (
                "Plotly figure spec as a JSON object with `data` (array of "
                "traces) and `layout` (layout dict). Traces can reference the "
                "last result's columns by name."
            ),
        },
        "source_sql": {
            "type": "string",
            "description": "Optional SQL that produced the underlying data.",
        },
        "pin": {
            "type": "boolean",
            "description": "If true, save to the chart gallery (default true).",
        },
    },
    "required": ["title", "plotly_spec"],
}


def _fill_columns(spec: dict, df: pd.DataFrame | None) -> dict:
    """Replace string trace x/y values matching column names with the column arrays."""
    if df is None or df.empty:
        return spec
    import copy

    spec = copy.deepcopy(spec)
    for trace in spec.get("data", []):
        for axis in ("x", "y", "z", "values", "labels", "marker.color", "text"):
            if axis in trace and isinstance(trace[axis], str) and trace[axis] in df.columns:
                trace[axis] = df[trace[axis]].tolist()
    return spec


def execute(params: dict, context: PluginContext) -> dict:
    title = (params.get("title") or "Custom chart").strip()
    spec = params.get("plotly_spec") or {}
    source_sql = params.get("source_sql")
    pin = params.get("pin", True)

    if not isinstance(spec, dict) or "data" not in spec:
        return {"success": False, "error": "plotly_spec must be a dict with a 'data' array"}

    filled = _fill_columns(spec, context.last_df)
    try:
        fig = Figure(filled)
    except Exception as e:
        return {"success": False, "error": f"Invalid Plotly spec: {e}"}

    if not (fig.layout.title and fig.layout.title.text):
        fig.update_layout(title=title)

    chart_json_str = fig.to_json()
    chart_json = json.loads(chart_json_str)

    saved_id = None
    if pin and context.store is not None and context.conversation_id:
        try:
            from query_desk.models import ChartGallery

            saved_id = str(uuid.uuid4())
            gallery = ChartGallery(
                id=saved_id,
                conversation_id=context.conversation_id,
                title=title,
                plotly_json=chart_json_str,
                source_sql=source_sql or context.last_sql or "",
            )
            context.store.save_chart(gallery)
        except Exception as e:
            return {
                "success": False,
                "error": f"Failed to save chart: {e}",
                "chart_json": chart_json,
            }

    return {
        "success": True,
        "title": title,
        "chart_id": saved_id,
        "pinned": bool(saved_id),
        "chart_json": chart_json,
    }

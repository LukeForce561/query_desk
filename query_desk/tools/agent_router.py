from __future__ import annotations

import json
import re
from typing import Any

import pandas as pd

from query_desk.tools.sql_executor import SQLExecutor
from query_desk.tools.sql_guard import validate_read_only
from query_desk.viz.recommender import recommend_chart


def resolve_result_frame(result: dict[str, Any], full_df: pd.DataFrame | None = None) -> pd.DataFrame:
    """Rebuild the *current results* frame for UI consumers from a run_sql result.

    ``result["rows"]`` is only the 50-row preview serialized into chat history
    for the LLM — rebuilding the visible/exportable/chartable frame from it
    silently truncates the data. Callers must pass the router's full frame
    (``AgentRouter.get_results()``), read synchronously right after
    ``execute_tool()`` in the same script run, as ``full_df``. Falls back to
    the preview only when no full frame is available (defensive).
    """
    if full_df is not None:
        return full_df
    return pd.DataFrame(result.get("rows", []), columns=result.get("columns", []))


class AgentRouter:
    def __init__(self, sql_executor: SQLExecutor):
        self.sql_executor = sql_executor
        self._last_df: pd.DataFrame | None = None
        self._last_sql: str | None = None

    def get_tool_definitions(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "run_sql",
                    "description": "Execute a SQL query against a named database connection and return the results",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "connection": {
                                "type": "string",
                                "description": "Name of the database connection to use",
                            },
                            "sql": {
                                "type": "string",
                                "description": "SQL query to execute",
                            },
                        },
                        "required": ["connection", "sql"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_tables",
                    "description": "List available tables and their schemas for a given connection",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "connection": {
                                "type": "string",
                                "description": "Name of the database connection",
                            },
                        },
                        "required": ["connection"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "generate_chart",
                    "description": "Generate a visualization from the last SQL query results",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "summarize",
                    "description": "Describe the result set in natural language",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "description": {
                                "type": "string",
                                "description": "Brief description of what was queried",
                            },
                        },
                        "required": ["description"],
                    },
                },
            },
        ]

    def execute_tool(self, tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "run_sql":
            connection = params.get("connection", "")
            sql = params.get("sql", "")
            ok, reason = validate_read_only(sql)
            if not ok:
                return {"success": False, "error": reason}
            try:
                df = self.sql_executor.execute_to_df(connection, sql)
                self._last_df = df
                self._last_sql = sql
                return {
                    "success": True,
                    "columns": list(df.columns),
                    "rows": df.head(50).to_dict(orient="records"),
                    "row_count": len(df),
                    "preview": df.head(10).to_string(),
                }
            except Exception as e:
                return {"success": False, "error": str(e)}

        elif tool_name == "list_tables":
            connection = params.get("connection", "")
            engine = self.sql_executor._engines.get(connection)
            if engine is None:
                return {"success": False, "error": f"Connection '{connection}' not found"}
            try:
                from sqlalchemy import inspect as sa_inspect, text
                tables = []
                with engine.connect() as conn:
                    if connection == "_local" or "duckdb" in str(engine.url):
                        rows = conn.execute(
                            text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'")
                        ).fetchall()
                        for r in rows:
                            tname = r[0]
                            cols = conn.execute(
                                text(f"SELECT column_name, data_type FROM information_schema.columns WHERE table_name = '{tname}'")
                            ).fetchall()
                            row_count = conn.execute(text(f"SELECT COUNT(*) FROM \"{tname}\"")).scalar()
                            tables.append({
                                "table": tname,
                                "columns": [{"name": c[0], "type": c[1]} for c in cols],
                                "row_count": row_count,
                            })
                    else:
                        inspector = sa_inspect(engine)
                        for tname in inspector.get_table_names()[:50]:
                            cols = [{"name": c["name"], "type": str(c["type"])} for c in inspector.get_columns(tname)]
                            row_count = conn.execute(text(f"SELECT COUNT(*) FROM \"{tname}\"")).scalar()
                            tables.append({
                                "table": tname,
                                "columns": cols,
                                "row_count": row_count,
                            })
                return {"success": True, "tables": tables, "connection": connection}
            except Exception as e:
                return {"success": False, "error": str(e)}

        elif tool_name == "generate_chart":
            if self._last_df is None or self._last_df.empty:
                return {"success": False, "error": "No data available. Run a query first."}
            try:
                from query_desk.viz.recommender import infer_types
                ct = infer_types(self._last_df)
                nc = [c for c, t in ct.items() if t == "numeric"]
                tc = [c for c, t in ct.items() if t == "datetime"]
                cc = [c for c, t in ct.items() if t == "categorical"]
                chart_type = "bar"
                if tc and nc:
                    chart_type = "line"
                elif cc and nc and self._last_df[cc[0]].nunique() <= 6:
                    chart_type = "pie"
                elif len(nc) >= 2:
                    chart_type = "scatter"
                elif nc:
                    chart_type = "histogram"
                from query_desk.viz.recommender import render_chart
                fig = render_chart(self._last_df, chart_type)
                if fig is None:
                    return {"success": False, "error": "Could not render chart"}
                chart_json = json.loads(fig.to_json())
                return {"success": True, "chart_json": chart_json, "chart_type": chart_type}
            except Exception as e:
                return {"success": False, "error": str(e)}

        elif tool_name == "summarize":
            if self._last_df is not None:
                rows = len(self._last_df)
                cols = len(self._last_df.columns)
                desc = params.get("description", "the data")
                return {"summary": f"Query returned {rows} rows × {cols} columns for {desc}."}
            return {"summary": "No query results available."}

        return {"error": f"Unknown tool: {tool_name}"}

    def has_results(self) -> bool:
        return self._last_df is not None

    def get_results(self) -> pd.DataFrame | None:
        return self._last_df

    def get_last_sql(self) -> str | None:
        return self._last_sql

    def clear_results(self):
        self._last_df = None
        self._last_sql = None

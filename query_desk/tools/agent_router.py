from __future__ import annotations

import json
import time
from typing import Any

import pandas as pd

from query_desk.plugins.access import is_enabled as _plugin_access_enabled
from query_desk.tools.sql_executor import SQLExecutor
from query_desk.tools.sql_guard import validate_read_only
from query_desk.viz.chart_editor import ChartConfig, build_chart

SUPERVISED_PLUGINS: set[str] = {"notify", "rest_api"}


def _session_active_connection() -> str:
    """Read the active connection from Streamlit session state if available."""
    try:
        import streamlit as st

        return st.session_state.get("active_connection", "_local") or "_local"
    except Exception:
        return "_local"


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
    def __init__(self, sql_executor: SQLExecutor, store=None, plugin_registry=None):
        self.sql_executor = sql_executor
        self.store = store
        self.plugin_registry = plugin_registry
        self.conversation_id: str | None = None
        self._last_df: pd.DataFrame | None = None
        self._last_sql: str | None = None
        # Per-conversation plugin overrides: {conv_id: {plugin_name: bool}}.
        # Truthy/Falsy override the global setting; absent keys fall through.
        self._plugin_overrides: dict[str, dict[str, bool]] = {}

    # ── Plugin access control ───────────────────────────────────────

    def set_plugin_override(
        self, conversation_id: str, plugin_name: str, enabled: bool
    ) -> None:
        """Per-conversation override. Pass `enabled=None` to clear."""
        if conversation_id not in self._plugin_overrides:
            self._plugin_overrides[conversation_id] = {}
        self._plugin_overrides[conversation_id][plugin_name] = bool(enabled)

    def clear_plugin_overrides(self, conversation_id: str | None = None) -> None:
        """Drop per-conversation overrides for one conv (or all)."""
        if conversation_id is None:
            self._plugin_overrides.clear()
        else:
            self._plugin_overrides.pop(conversation_id, None)

    def plugin_enabled(self, tool_name: str) -> bool:
        """Check whether a plugin should be dispatched right now.

        Combines the global default (from DuckDB) with the per-conversation
        override. Returns False if the plugin is unknown / not registered.
        """
        registered = list(self.plugin_registry.names()) if self.plugin_registry else []
        globals_ = self.store.get_plugin_settings() if self.store is not None else {}
        return _plugin_access_enabled(
            tool_name,
            registered=registered,
            global_settings=globals_,
            overrides=self._plugin_overrides,
            conversation_id=self.conversation_id,
        )

    def get_tool_definitions(self) -> list[dict]:
        defs = [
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
                        "properties": {
                            "description": {
                                "type": "string",
                                "description": "Chart description",
                            },
                        },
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
        if self.plugin_registry is not None:
            all_plugin_defs = self.plugin_registry.tool_definitions()
            # Filter out plugins the current conversation has disabled
            for d in all_plugin_defs:
                fn = d.get("function", {})
                name = fn.get("name", "")
                if name and self.plugin_enabled(name):
                    defs.append(d)
        return defs

    def execute_tool(self, tool_name: str, params: dict[str, Any], force: bool = False) -> dict[str, Any]:
        if tool_name == "run_sql":
            connection = params.get("connection", "") or _session_active_connection()
            sql = params.get("sql", "")
            ok, reason = validate_read_only(sql)
            if not ok:
                return {"success": False, "error": reason}
            t0 = time.perf_counter()
            try:
                df = self.sql_executor.execute_to_df(connection, sql)
                self._last_df = df
                self._last_sql = sql
                self._audit(connection, sql, len(df), t0, True, None)
                # Payload shape is main's contract (success/columns/rows/
                # row_count/preview — rows is the 50-row LLM preview, the
                # full frame lives in _last_df for resolve_result_frame).
                # Canvas's duration/connection extras are not added here:
                # duration is audit-logged above and timed by the UI
                # consumer for telemetry; connection is in the params.
                return {
                    "success": True,
                    "columns": list(df.columns),
                    "rows": df.head(50).to_dict(orient="records"),
                    "row_count": len(df),
                    "preview": df.head(10).to_string(),
                }
            except Exception as e:
                self._audit(connection, sql, 0, t0, False, str(e))
                return {"success": False, "error": str(e)}

        elif tool_name == "list_tables":
            connection = params.get("connection", "")
            engine = self.sql_executor._engines.get(connection)
            if engine is None:
                return {"success": False, "error": f"Connection '{connection}' not found"}
            try:
                from sqlalchemy import inspect as sa_inspect
                from sqlalchemy import text

                tables = []
                with engine.connect() as conn:
                    if connection == "_local" or "duckdb" in str(engine.url):
                        rows = conn.execute(
                            text(
                                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
                            )
                        ).fetchall()
                        for r in rows:
                            tname = r[0]
                            cols = conn.execute(
                                text(
                                    f"SELECT column_name, data_type FROM information_schema.columns WHERE table_name = '{tname}'"
                                )
                            ).fetchall()
                            row_count = conn.execute(
                                text(f'SELECT COUNT(*) FROM "{tname}"')
                            ).scalar()
                            tables.append(
                                {
                                    "table": tname,
                                    "columns": [{"name": c[0], "type": c[1]} for c in cols],
                                    "row_count": row_count,
                                }
                            )
                    else:
                        inspector = sa_inspect(engine)
                        for tname in inspector.get_table_names()[:50]:
                            cols = [
                                {"name": c["name"], "type": str(c["type"])}
                                for c in inspector.get_columns(tname)
                            ]
                            row_count = conn.execute(
                                text(f'SELECT COUNT(*) FROM "{tname}"')
                            ).scalar()
                            tables.append(
                                {
                                    "table": tname,
                                    "columns": cols,
                                    "row_count": row_count,
                                }
                            )
                if not tables:
                    return {
                        "success": True,
                        "tables": [],
                        "connection": connection,
                        "message": f"No tables found in `{connection}`.",
                    }
                return {"success": True, "tables": tables, "connection": connection}
            except Exception as e:
                return {"success": False, "error": str(e)}

        elif tool_name == "generate_chart":
            if self._last_df is None or self._last_df.empty:
                return {"success": False, "error": "No data available. Run a query first."}
            try:
                # Use the chart editor's auto-config path.
                cfg = ChartConfig(chart_type="auto")
                fig = build_chart(self._last_df, cfg)
                if fig is None:
                    return {"success": False, "error": "Could not render chart"}
                chart_json = json.loads(fig.to_json())
                return {"success": True, "chart_json": chart_json, "chart_type": cfg.chart_type}
            except Exception as e:
                return {"success": False, "error": str(e)}

        elif tool_name == "summarize":
            if self._last_df is not None:
                rows = len(self._last_df)
                cols = len(self._last_df.columns)
                desc = params.get("description", "the data")
                return {"summary": f"Query returned {rows} rows × {cols} columns for {desc}."}
            return {"summary": "No query results available."}

        if self.plugin_registry is not None and self.plugin_registry.get(tool_name) is not None:
            # Defense-in-depth: even if the LLM tried to call a disabled plugin
            # (e.g. because get_tool_definitions was bypassed), block here.
            if not self.plugin_enabled(tool_name):
                return {
                    "success": False,
                    "error": (
                        f"Plugin '{tool_name}' is currently disabled for this conversation. "
                        "Re-enable it from the Tools → Plugins panel in the sidebar."
                    ),
                }

            # Supervised-plugin gating: side-effecting plugins return a
            # pending state unless the user has approved or chosen
            # "always allow" for this conversation.
            if tool_name in SUPERVISED_PLUGINS and not force:
                always_allowed = (
                    self.store.get_always_allowed_plugins(self.conversation_id)
                    if self.store is not None
                    else {}
                )
                if not always_allowed.get(tool_name, False):
                    return {
                        "success": False,
                        "pending_approval": True,
                        "tool": tool_name,
                        "params": params,
                        "message": f"Plugin '{tool_name}' requires approval.",
                    }
            from query_desk.plugins import PluginContext

            ctx = PluginContext(
                last_df=self._last_df,
                last_sql=self._last_sql,
                conversation_id=self.conversation_id,
                store=self.store,
            )
            t0 = time.perf_counter()
            params_str = str(params)[:500]
            result = self.plugin_registry.execute(tool_name, params, ctx)
            if ctx.last_df is not None and ctx.last_df is not self._last_df:
                self._last_df = ctx.last_df
            try:
                self._audit_plugin(
                    tool_name,
                    params_str,
                    result,
                    t0,
                    success=result.get("success", False),
                    error=result.get("error"),
                )
            except Exception:
                pass
            return result

        return {"error": f"Unknown tool: {tool_name}"}

    def has_results(self) -> bool:
        return self._last_df is not None

    def _audit(
        self, connection: str, sql: str, row_count: int, t0: float, success: bool, error: str | None
    ):
        """Record this query in the audit log, if a store is attached."""
        if self.store is None:
            return
        try:
            duration_ms = int((time.perf_counter() - t0) * 1000)
            self.store.log_query(
                connection=connection,
                sql=sql,
                conversation_id=self.conversation_id,
                source="agent",
                row_count=row_count,
                duration_ms=duration_ms,
                success=success,
                error=error,
            )
        except Exception:
            pass  # audit logging must never break query flow

    def _audit_plugin(
        self,
        tool_name: str,
        params_str: str,
        result: dict,
        t0: float,
        *,
        success: bool,
        error: str | None,
    ):
        """Record every plugin execution in the audit log (source='plugin')."""
        if self.store is None:
            return
        try:
            duration_ms = int((time.perf_counter() - t0) * 1000)
            sql_text = f"plugin:{tool_name} params={params_str}"
            self.store.log_query(
                connection="<plugin>",
                sql=sql_text,
                conversation_id=self.conversation_id,
                source="plugin",
                row_count=0,
                duration_ms=duration_ms,
                success=success,
                error=error,
            )
        except Exception:
            pass

    def get_results(self) -> pd.DataFrame | None:
        return self._last_df

    def get_last_sql(self) -> str | None:
        return self._last_sql

    def clear_results(self):
        self._last_df = None
        self._last_sql = None

"""AgentRouter end-to-end tests with a real DuckDB _local engine.

Covers: run_sql, list_tables, generate_chart, summarize, plugin dispatch,
audit emission, and tool definition shape with/without plugin registry.
"""

from __future__ import annotations

import pytest

from query_desk.plugins import PluginRegistry
from query_desk.plugins.builtins import python_transform, render_viz
from query_desk.tools.agent_router import AgentRouter
from query_desk.tools.sql_executor import SQLExecutor


@pytest.fixture
def local_router(sample_engine, tmp_store):
    """AgentRouter wired to a real DuckDB _local engine + a ConversationStore."""
    ex = SQLExecutor()
    ex.register_engine(
        "_local",
        f"duckdb:///{sample_engine.url.database}",
        dialect="duckdb",
        limits={"max_rows": 100, "max_seconds": 30},
    )
    router = AgentRouter(sql_executor=ex, store=tmp_store)
    return router, tmp_store


class TestRunSqlWithLocalEngine:
    def test_select_returns_full_shape(self, local_router):
        router, store = local_router
        result = router.execute_tool(
            "run_sql",
            {
                "connection": "_local",
                "sql": "SELECT order_id, region, revenue FROM sales_orders LIMIT 3",
            },
        )
        assert result["success"] is True
        assert "columns" in result
        assert "rows" in result
        assert "row_count" in result
        assert "preview" in result
        assert result["row_count"] == 3
        assert set(result["columns"]) == {"order_id", "region", "revenue"}

    def test_drop_table_blocked_by_safety(self, local_router):
        router, store = local_router
        result = router.execute_tool(
            "run_sql",
            {
                "connection": "_local",
                "sql": "DROP TABLE sales_orders",
            },
        )
        assert result["success"] is False
        assert "blocked" in result["error"].lower() or "read" in result["error"].lower()

    def test_sets_last_df_and_last_sql(self, local_router):
        router, store = local_router
        router.execute_tool(
            "run_sql",
            {
                "connection": "_local",
                "sql": "SELECT * FROM sales_orders LIMIT 1",
            },
        )
        assert router._last_df is not None
        assert router._last_sql == "SELECT * FROM sales_orders LIMIT 1"

    def test_audit_logged_with_source_agent(self, local_router):
        router, store = local_router
        router.execute_tool(
            "run_sql",
            {
                "connection": "_local",
                "sql": "SELECT 1 AS x",
            },
        )
        audit = store.list_query_audit(connection="_local")
        assert len(audit) >= 1
        assert audit[0]["source"] == "agent"
        assert "SELECT 1 AS x" in audit[0]["sql"]


class TestListTablesWithLocalEngine:
    def test_returns_three_sample_tables(self, local_router):
        router, store = local_router
        result = router.execute_tool("list_tables", {"connection": "_local"})
        assert result["success"] is True
        names = {t["table"] for t in result["tables"]}
        assert {"sales_orders", "customers", "web_events"} <= names

    def test_columns_populated(self, local_router):
        router, store = local_router
        result = router.execute_tool("list_tables", {"connection": "_local"})
        for t in result["tables"]:
            assert "columns" in t
            assert "row_count" in t
            assert t["row_count"] > 0

    def test_unknown_connection_returns_error(self, local_router):
        router, store = local_router
        result = router.execute_tool("list_tables", {"connection": "ghost"})
        assert result["success"] is False
        assert "ghost" in result["error"].lower()


class TestSummarize:
    def test_with_data(self, local_router):
        router, store = local_router
        router.execute_tool(
            "run_sql",
            {
                "connection": "_local",
                "sql": "SELECT * FROM sales_orders LIMIT 5",
            },
        )
        result = router.execute_tool("summarize", {"description": "sales data"})
        assert "5 rows" in result["summary"]
        assert "sales data" in result["summary"]

    def test_without_data(self, local_router):
        router, store = local_router
        result = router.execute_tool("summarize", {"description": "x"})
        assert "no" in result["summary"].lower()


class TestGenerateChart:
    def test_no_data_fails(self, local_router):
        router, store = local_router
        result = router.execute_tool("generate_chart", {})
        assert result["success"] is False

    def test_with_data_returns_chart_json(self, local_router):
        router, store = local_router
        router.execute_tool(
            "run_sql",
            {
                "connection": "_local",
                "sql": "SELECT region, SUM(revenue) AS rev FROM sales_orders GROUP BY region",
            },
        )
        result = router.execute_tool("generate_chart", {})
        assert result["success"] is True
        assert "chart_json" in result
        assert result["chart_json"]["data"]


class TestPluginDispatch:
    def test_plugin_runs_via_router(self, local_router):
        router, store = local_router
        reg = PluginRegistry()
        reg.register(python_transform)
        router.plugin_registry = reg
        router.execute_tool(
            "run_sql",
            {
                "connection": "_local",
                "sql": "SELECT * FROM sales_orders LIMIT 3",
            },
        )
        result = router.execute_tool(
            "python_transform",
            {
                "code": "result = df.head(2)",
            },
        )
        assert result["success"] is True
        assert result.get("row_count") == 2

    def test_plugin_can_replace_last_df(self, local_router):
        router, store = local_router
        reg = PluginRegistry()
        reg.register(python_transform)
        router.plugin_registry = reg
        router.execute_tool(
            "run_sql",
            {
                "connection": "_local",
                "sql": "SELECT * FROM sales_orders LIMIT 3",
            },
        )
        _ = len(router._last_df)
        router.execute_tool(
            "python_transform",
            {
                "code": "result = df.iloc[[0]]",
            },
        )
        # replace_last=True is default → last_df is now 1-row DataFrame
        assert len(router._last_df) == 1

    def test_plugin_audit_logged(self, local_router):
        router, store = local_router
        reg = PluginRegistry()
        reg.register(python_transform)
        router.plugin_registry = reg
        router.execute_tool(
            "run_sql",
            {
                "connection": "_local",
                "sql": "SELECT * FROM sales_orders LIMIT 1",
            },
        )
        router.execute_tool("python_transform", {"code": "result = df"})
        audit = store.list_query_audit(connection="<plugin>")
        assert len(audit) == 1
        assert audit[0]["source"] == "plugin"


class TestToolDefinitions:
    def test_builtin_tools_present(self, local_router):
        router, store = local_router
        defs = router.get_tool_definitions()
        names = {d["function"]["name"] for d in defs}
        assert {"run_sql", "list_tables", "generate_chart", "summarize"} <= names

    def test_plugin_tools_merged_in(self, local_router):
        router, store = local_router
        reg = PluginRegistry()
        reg.register(python_transform)
        reg.register(render_viz)
        router.plugin_registry = reg
        defs = router.get_tool_definitions()
        names = {d["function"]["name"] for d in defs}
        assert "python_transform" in names
        assert "render_viz" in names

    def test_unknown_tool_returns_error(self, local_router):
        router, store = local_router
        result = router.execute_tool("ghost_tool", {})
        assert "error" in result
        assert "ghost_tool" in result["error"]

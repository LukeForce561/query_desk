"""Tests for AgentRouter."""

from __future__ import annotations

from unittest.mock import MagicMock

import pandas as pd
import pytest

from query_desk.plugins import Plugin, PluginRegistry
from query_desk.tools.agent_router import AgentRouter


@pytest.fixture
def fake_executor():
    ex = MagicMock()
    ex._engines = {"_local": MagicMock()}
    ex.rate_limiter = MagicMock()
    ex.rate_limiter.check_db.return_value = (True, 0.0)
    ex.rate_limiter.check_llm.return_value = (True, 0.0)
    return ex


@pytest.fixture
def router(fake_executor):
    return AgentRouter(fake_executor, store=None)


class TestRunSql:
    def test_success(self, router, fake_executor):
        df = pd.DataFrame({"a": [1, 2]})
        fake_executor.execute_to_df.return_value = df
        r = router.execute_tool("run_sql", {"connection": "_local", "sql": "SELECT 1"})
        assert r["success"] is True
        assert r["row_count"] == 2
        assert r["columns"] == ["a"]

    def test_safety_blocks_drop(self, router, fake_executor):
        r = router.execute_tool("run_sql", {"connection": "_local", "sql": "DROP TABLE x"})
        assert r["success"] is False
        assert "read-only" in r["error"].lower()
        fake_executor.execute_to_df.assert_not_called()

    def test_sets_last_df(self, router, fake_executor):
        df = pd.DataFrame({"a": [1]})
        fake_executor.execute_to_df.return_value = df
        router.execute_tool("run_sql", {"connection": "_local", "sql": "SELECT 1"})
        assert router._last_df is df
        assert router._last_sql == "SELECT 1"

    def test_exception(self, router, fake_executor):
        fake_executor.execute_to_df.side_effect = Exception("DB boom")
        r = router.execute_tool("run_sql", {"connection": "_local", "sql": "SELECT 1"})
        assert r["success"] is False
        assert "DB boom" in r["error"]


class TestListTables:
    def test_connection_not_found(self, router):
        r = router.execute_tool("list_tables", {"connection": "nonexistent"})
        assert r["success"] is False
        assert "not found" in r["error"].lower()

    def test_empty(self, router, fake_executor):
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = []
        engine = MagicMock()
        engine.connect.return_value.__enter__.return_value = conn
        engine.connect.return_value.__exit__.return_value = False
        fake_executor._engines = {"_local": engine}
        r = router.execute_tool("list_tables", {"connection": "_local"})
        assert r["success"] is True
        assert "No tables found" in r.get("message", "")


class TestSummarize:
    def test_with_results(self, router):
        router._last_df = pd.DataFrame({"a": [1, 2, 3]})
        r = router.execute_tool("summarize", {"description": "x"})
        assert "3 rows × 1 columns" in r["summary"]

    def test_no_results(self, router):
        r = router.execute_tool("summarize", {"description": "x"})
        assert "No query results" in r["summary"]


class TestGenerateChart:
    def test_no_data(self, router):
        r = router.execute_tool("generate_chart", {})
        assert r["success"] is False

    def test_with_data(self, router):
        router._last_df = pd.DataFrame({"category": ["A", "B"], "value": [10, 20]})
        r = router.execute_tool("generate_chart", {"description": "bar"})
        assert r["success"] is True
        assert "chart_json" in r


class TestUnknownTool:
    def test_unknown(self, router):
        r = router.execute_tool("nope", {})
        assert "Unknown tool" in r["error"]


class TestPluginDispatch:
    def test_dispatched(self, fake_executor):
        class P(Plugin):
            NAME = "hi"
            DESCRIPTION = "x"
            PARAMETERS_SCHEMA = {"type": "object", "properties": {}, "required": []}

            def execute(self, params, context):
                return {"success": True, "msg": "hi"}

        reg = PluginRegistry()
        reg.register(P(), source="t")
        r = AgentRouter(fake_executor, store=None, plugin_registry=reg)
        res = r.execute_tool("hi", {})
        assert res["success"] is True
        assert res["msg"] == "hi"

    def test_plugin_replaces_last_df(self, fake_executor):
        class P(Plugin):
            NAME = "xform"
            DESCRIPTION = "x"
            PARAMETERS_SCHEMA = {"type": "object", "properties": {}, "required": []}

            def execute(self, params, context):
                context.last_df = pd.DataFrame({"new": [42]})
                return {"success": True}

        reg = PluginRegistry()
        reg.register(P(), source="t")
        r = AgentRouter(fake_executor, store=None, plugin_registry=reg)
        r._last_df = pd.DataFrame({"old": [1]})
        r.execute_tool("xform", {})
        assert "new" in r._last_df.columns


class TestToolDefinitions:
    def test_builtins(self, router):
        names = {d["function"]["name"] for d in router.get_tool_definitions()}
        assert "run_sql" in names
        assert "list_tables" in names

    def test_plugins_merged(self, fake_executor):
        class P(Plugin):
            NAME = "plug"
            DESCRIPTION = "x"
            PARAMETERS_SCHEMA = {"type": "object", "properties": {}, "required": []}

            def execute(self, params, context):
                return {"success": True}

        reg = PluginRegistry()
        reg.register(P(), source="t")
        r = AgentRouter(fake_executor, store=None, plugin_registry=reg)
        names = {d["function"]["name"] for d in r.get_tool_definitions()}
        assert "run_sql" in names
        assert "plug" in names

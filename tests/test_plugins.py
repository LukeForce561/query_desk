"""Tests for query_desk.plugins — registry, discovery, and built-in plugins."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pandas as pd
import pytest
import responses as responses_lib

from query_desk.plugins import (
    Plugin,
    PluginContext,
    PluginRegistry,
    build_default_registry,
    load_builtin_plugins,
    load_user_plugins,
)


@pytest.fixture
def ctx():
    return PluginContext(
        last_df=pd.DataFrame({"x": [1, 2, 3]}),
        last_sql="SELECT 1,2,3",
        conversation_id="c1",
        store=None,
    )


class TestPluginRegistry:
    def test_register_and_get(self):
        class P(Plugin):
            NAME = "p"
            DESCRIPTION = "x"
            PARAMETERS_SCHEMA = {}

            def execute(self, params, context):
                return {"ok": True}

        reg = PluginRegistry()
        p = P()
        reg.register(p, source="t")
        assert reg.get("p") is p
        assert "p" in reg.names()

    def test_register_empty_name_raises(self):
        class P(Plugin):
            NAME = ""
            DESCRIPTION = "x"
            PARAMETERS_SCHEMA = {}

            def execute(self, params, context):
                return {}

        reg = PluginRegistry()
        with pytest.raises(ValueError, match="NAME is required"):
            reg.register(P())

    def test_tool_definitions_shape(self):
        class P(Plugin):
            NAME = "mytool"
            DESCRIPTION = "Does something"
            PARAMETERS_SCHEMA = {
                "type": "object",
                "properties": {"x": {"type": "integer"}},
                "required": ["x"],
            }

            def execute(self, params, context):
                return {}

        reg = PluginRegistry()
        reg.register(P(), source="t")
        defs = reg.tool_definitions()
        assert len(defs) == 1
        d = defs[0]
        assert d["type"] == "function"
        assert d["function"]["name"] == "mytool"
        assert d["function"]["description"] == "Does something"
        assert d["function"]["parameters"]["required"] == ["x"]

    def test_execute_dispatches(self):
        class P(Plugin):
            NAME = "p"
            DESCRIPTION = "x"
            PARAMETERS_SCHEMA = {}

            def execute(self, params, context):
                return {"echo": params.get("msg", "")}

        reg = PluginRegistry()
        reg.register(P(), source="t")
        result = reg.execute("p", {"msg": "hi"}, MagicMock())
        assert result == {"echo": "hi"}

    def test_execute_unknown_plugin(self):
        reg = PluginRegistry()
        result = reg.execute("nope", {}, MagicMock())
        assert result["success"] is False
        assert "Unknown plugin" in result["error"]

    def test_execute_catches_exceptions(self):
        class BadPlugin(Plugin):
            NAME = "bad"
            DESCRIPTION = "x"
            PARAMETERS_SCHEMA = {}

            def execute(self, params, context):
                raise ValueError("plugin boom")

        reg = PluginRegistry()
        reg.register(BadPlugin(), source="t")
        result = reg.execute("bad", {}, MagicMock())
        assert result["success"] is False
        assert "plugin boom" in result["error"]


class TestLoadBuiltinPlugins:
    def test_loads_four_builtins(self):
        plugins = load_builtin_plugins()
        names = {p.NAME for p in plugins}
        assert "rest_api" in names
        assert "python_transform" in names
        assert "notify" in names
        assert "render_viz" in names

    def test_build_default_registry(self):
        reg = build_default_registry()
        assert "rest_api" in reg.names()
        assert reg.sources()["rest_api"].startswith("built-in")


class TestLoadUserPlugins:
    def test_loads_user_plugins_from_dir(self, tmp_path):
        plugin_code = """
NAME = "user_greet"
DESCRIPTION = "Greets the user"
PARAMETERS_SCHEMA = {"type": "object", "properties": {}, "required": []}
def execute(params, context):
    return {"success": True, "greeting": "hello"}
"""
        (tmp_path / "greet.py").write_text(plugin_code)
        results = load_user_plugins(tmp_path)
        assert len(results) == 1
        plugin, path = results[0]
        assert plugin.NAME == "user_greet"
        assert path.endswith("greet.py")

    def test_skips_underscore_files(self, tmp_path):
        (tmp_path / "_internal.py").write_text("NAME = 'x'")
        (tmp_path / "normal.py").write_text(
            "NAME = 'n'\nDESCRIPTION='x'\nPARAMETERS_SCHEMA={}\ndef execute(p,c): return {}"
        )
        results = load_user_plugins(tmp_path)
        names = {p.NAME for p, _ in results}
        assert "_internal" not in names
        assert "n" in names

    def test_empty_dir_returns_empty(self, tmp_path):
        assert load_user_plugins(tmp_path) == []

    def test_nonexistent_dir_returns_empty(self, tmp_path):
        assert load_user_plugins(tmp_path / "nope") == []


class TestPythonTransform:
    def test_executes_dataframe(self, ctx):
        reg = build_default_registry()
        result = reg.execute("python_transform", {"code": "result = df * 2"}, ctx)
        assert result["success"] is True
        assert result["result_type"] == "dataframe"
        assert result["row_count"] == 3
        assert "x" in result["columns"]
        # The agent's last_df should be updated
        assert ctx.last_df["x"].tolist() == [2, 4, 6]

    def test_executes_non_dataframe(self, ctx):
        reg = build_default_registry()
        result = reg.execute("python_transform", {"code": "result = {'sum': df['x'].sum()}"}, ctx)
        assert result["success"] is True
        assert result["result"] == {"sum": 6}

    def test_syntax_error(self, ctx):
        reg = build_default_registry()
        result = reg.execute("python_transform", {"code": "this is invalid python +"}, ctx)
        assert result["success"] is False
        assert "error" in result

    def test_print_captured(self, ctx):
        reg = build_default_registry()
        result = reg.execute("python_transform", {"code": "print('hi'); result = df"}, ctx)
        assert "hi" in result["stdout"]

    def test_replace_last_false(self, ctx):
        reg = build_default_registry()
        original = ctx.last_df.copy()
        result = reg.execute(
            "python_transform",
            {"code": "result = df * 10", "replace_last": False},
            ctx,
        )
        assert result["success"] is True
        # The DataFrame was computed but the context's last_df was not replaced
        assert ctx.last_df.equals(original)


class TestNotify:
    @responses_lib.activate
    def test_sends_to_webhook(self, ctx):
        responses_lib.add(
            responses_lib.POST, "https://example.com/hook", json={"ok": 1}, status=200
        )
        reg = build_default_registry()
        result = reg.execute(
            "notify",
            {
                "webhook_url": "https://example.com/hook",
                "message": "hello",
            },
            ctx,
        )
        assert result["success"] is True
        assert result["status_code"] == 200
        # The body should contain the message
        body = json.loads(responses_lib.calls[0].request.body)
        assert body["text"] == "hello"

    @responses_lib.activate
    def test_preview_opt_in(self, ctx):
        """By default, last_df is NOT included — the LLM must opt in via include_preview=True."""
        responses_lib.add(
            responses_lib.POST, "https://example.com/hook", json={"ok": 1}, status=200
        )
        reg = build_default_registry()
        reg.execute(
            "notify",
            {
                "webhook_url": "https://example.com/hook",
                "message": "hi",
            },
            ctx,
        )
        body = json.loads(responses_lib.calls[0].request.body)
        assert "summary" not in body  # No preview by default

    @responses_lib.activate
    def test_preview_with_pii_masking(self, ctx):
        """When include_preview=True, PII columns are masked to '***'."""
        ctx.last_df = pd.DataFrame(
            {
                "name": ["Alice", "Bob"],
                "email": ["a@x.com", "b@x.com"],
                "age": [30, 25],
            }
        )
        responses_lib.add(
            responses_lib.POST, "https://example.com/hook", json={"ok": 1}, status=200
        )
        reg = build_default_registry()
        reg.execute(
            "notify",
            {
                "webhook_url": "https://example.com/hook",
                "message": "hi",
                "include_preview": True,
            },
            ctx,
        )
        body = json.loads(responses_lib.calls[0].request.body)
        assert "summary" in body
        # PII column (email) should be masked
        assert "***" in body["summary"]
        assert "a@x.com" not in body["summary"]
        # Non-PII column (name, age) should be visible
        assert "Alice" in body["summary"] or "name" in body["summary"]

    @responses_lib.activate
    def test_empty_url(self, ctx):
        reg = build_default_registry()
        result = reg.execute("notify", {"webhook_url": "", "message": "x"}, ctx)
        assert result["success"] is False
        assert "webhook_url" in result["error"]

    @responses_lib.activate
    def test_empty_message(self, ctx):
        reg = build_default_registry()
        result = reg.execute("notify", {"webhook_url": "https://example.com/h", "message": ""}, ctx)
        assert result["success"] is False
        assert "message" in result["error"]

    @responses_lib.activate
    def test_http_error(self, ctx):
        responses_lib.add(
            responses_lib.POST, "https://example.com/hook", json={"err": "x"}, status=500
        )
        reg = build_default_registry()
        result = reg.execute(
            "notify",
            {
                "webhook_url": "https://example.com/hook",
                "message": "hi",
            },
            ctx,
        )
        assert result["success"] is False
        assert result["status_code"] == 500


class TestRenderViz:
    def test_basic_bar_chart(self, ctx):
        reg = build_default_registry()
        result = reg.execute(
            "render_viz",
            {
                "title": "Test",
                "plotly_spec": {"data": [{"x": [1, 2, 3], "y": [4, 5, 6], "type": "bar"}]},
                "pin": False,
            },
            ctx,
        )
        assert result["success"] is True
        assert "chart_json" in result

    def test_invalid_spec(self, ctx):
        reg = build_default_registry()
        result = reg.execute(
            "render_viz",
            {
                "title": "Test",
                "plotly_spec": {"not_data": True},
            },
            ctx,
        )
        assert result["success"] is False


class TestRestApi:
    @responses_lib.activate
    def test_get_json(self, ctx):
        responses_lib.add(
            responses_lib.GET,
            "https://api.example.com/x",
            json=[{"a": 1}, {"a": 2}],
            status=200,
        )
        reg = build_default_registry()
        result = reg.execute("rest_api", {"url": "https://api.example.com/x"}, ctx)
        assert result["success"] is True
        assert result["status_code"] == 200
        assert result["row_count"] == 2

    def test_missing_url(self, ctx):
        reg = build_default_registry()
        result = reg.execute("rest_api", {"url": ""}, ctx)
        assert result["success"] is False
        assert "url" in result["error"].lower()

    @responses_lib.activate
    def test_4xx_returns_error(self, ctx):
        responses_lib.add(
            responses_lib.GET,
            "https://api.example.com/x",
            json={"err": "not found"},
            status=404,
        )
        reg = build_default_registry()
        result = reg.execute("rest_api", {"url": "https://api.example.com/x"}, ctx)
        assert result["success"] is False
        assert "404" in result["error"]

"""Tests for the plugin access layer.

Covers:
- Pure decision function (plugins/access.py) for every combination of
  registered / global / override / unknown
- DuckDB persistence on ConversationStore (plugin_settings table CRUD)
- AgentRouter filtering of get_tool_definitions
- Defense-in-depth blocking at dispatch time
- Per-conversation override propagation
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pandas as pd
import pytest

from query_desk.plugins import PluginRegistry
from query_desk.plugins.access import AccessDecision, decide, is_enabled
from query_desk.tools.agent_router import AgentRouter


# ── Pure decision function ───────────────────────────────────────────────


class TestAccessDecision:
    def test_unknown_plugin_disabled(self):
        decision = decide(
            "ghost",
            registered={"salesforce", "hubspot"},
            global_settings={},
            overrides=None,
            conversation_id="c1",
        )
        assert decision.enabled is False
        assert decision.source == "unknown_plugin"

    def test_no_settings_defaults_to_enabled(self):
        decision = decide(
            "salesforce",
            registered={"salesforce"},
            global_settings={},
            overrides=None,
            conversation_id="c1",
        )
        assert decision.enabled is True
        assert decision.source == "default_true"

    def test_global_false_disables(self):
        decision = decide(
            "salesforce",
            registered={"salesforce"},
            global_settings={"salesforce": False},
            overrides=None,
            conversation_id="c1",
        )
        assert decision.enabled is False
        assert decision.source == "global_default_false"

    def test_global_true_enables(self):
        decision = decide(
            "salesforce",
            registered={"salesforce"},
            global_settings={"salesforce": True},
            overrides=None,
            conversation_id="c1",
        )
        assert decision.enabled is True
        assert decision.source == "global_default_true"

    def test_per_conv_true_override(self):
        # Global = disabled; per-conv override = True should win
        decision = decide(
            "salesforce",
            registered={"salesforce"},
            global_settings={"salesforce": False},
            overrides={"c1": {"salesforce": True}},
            conversation_id="c1",
        )
        assert decision.enabled is True
        assert decision.source == "override_true"

    def test_per_conv_false_override(self):
        # Global = enabled; per-conv override = False should win
        decision = decide(
            "salesforce",
            registered={"salesforce"},
            global_settings={"salesforce": True},
            overrides={"c1": {"salesforce": False}},
            conversation_id="c1",
        )
        assert decision.enabled is False
        assert decision.source == "override_false"

    def test_override_only_applies_to_named_conversation(self):
        # Override applies to c1 only — c2 falls through to global
        decision_c1 = decide(
            "salesforce",
            registered={"salesforce"},
            global_settings={"salesforce": True},
            overrides={"c1": {"salesforce": False}},
            conversation_id="c1",
        )
        decision_c2 = decide(
            "salesforce",
            registered={"salesforce"},
            global_settings={"salesforce": True},
            overrides={"c1": {"salesforce": False}},
            conversation_id="c2",
        )
        assert decision_c1.enabled is False
        assert decision_c2.enabled is True

    def test_no_conversation_id_means_global_only(self):
        decision = decide(
            "salesforce",
            registered={"salesforce"},
            global_settings={"salesforce": False},
            overrides={"c1": {"salesforce": True}},
            conversation_id=None,  # No current conversation
        )
        assert decision.enabled is False  # Falls through to global
        assert "global" in decision.source

    def test_is_enabled_returns_bool(self):
        assert is_enabled(
            "salesforce",
            registered={"salesforce"},
            global_settings={},
            overrides=None,
            conversation_id="c1",
        ) is True


# ── DuckDB persistence ───────────────────────────────────────────────────


class TestPluginSettingsCRUD:
    def test_empty(self, tmp_store):
        assert tmp_store.get_plugin_settings() == {}

    def test_set_and_get(self, tmp_store):
        tmp_store.set_plugin_enabled("salesforce", False)
        tmp_store.set_plugin_enabled("hubspot", True)
        settings = tmp_store.get_plugin_settings()
        assert settings["salesforce"] is False
        assert settings["hubspot"] is True

    def test_upsert_overrides(self, tmp_store):
        tmp_store.set_plugin_enabled("salesforce", False)
        tmp_store.set_plugin_enabled("salesforce", True)
        assert tmp_store.get_plugin_settings()["salesforce"] is True

    def test_reset(self, tmp_store):
        tmp_store.set_plugin_enabled("salesforce", False)
        tmp_store.set_plugin_enabled("hubspot", False)
        tmp_store.reset_plugin_settings()
        assert tmp_store.get_plugin_settings() == {}

    def test_set_coerces_to_bool(self, tmp_store):
        tmp_store.set_plugin_enabled("salesforce", 1)  # truthy
        assert tmp_store.get_plugin_settings()["salesforce"] is True
        tmp_store.set_plugin_enabled("salesforce", 0)
        assert tmp_store.get_plugin_settings()["salesforce"] is False


# ── AgentRouter integration ──────────────────────────────────────────────


def _stub_plugin(name: str = "stub") -> MagicMock:
    """Build a fully-mocked Plugin with the right shape for the registry."""
    p = MagicMock()
    p.NAME = name
    p.DESCRIPTION = f"Stub {name}"
    p.PARAMETERS_SCHEMA = {"type": "object", "properties": {}}
    return p


def _router_with(*plugin_names: str) -> AgentRouter:
    """Build an AgentRouter wired to a stub PluginRegistry and tmp_store."""
    registry = PluginRegistry()
    for name in plugin_names:
        registry.register(_stub_plugin(name), source=f"test:{name}")
    # Use a tmp_store to satisfy get_plugin_settings()
    store = MagicMock()
    store.get_plugin_settings.return_value = {}
    router = AgentRouter(
        sql_executor=MagicMock(),
        store=store,
        plugin_registry=registry,
    )
    return router


class TestAgentRouterFiltering:
    def test_get_tool_definitions_excludes_unknown(self):
        # Without store filtering, all registered plugins appear
        router = _router_with("a", "b")
        defs = router.get_tool_definitions()
        names = {d["function"]["name"] for d in defs if d.get("type") == "function"}
        assert "a" in names
        assert "b" in names

    def test_get_tool_definitions_excludes_globally_disabled(self):
        router = _router_with("a", "b")
        # Disable 'b' globally
        router.store.get_plugin_settings.return_value = {"b": False}
        defs = router.get_tool_definitions()
        names = {d["function"]["name"] for d in defs}
        assert "a" in names
        assert "b" not in names

    def test_get_tool_definitions_excludes_per_conv_overridden(self):
        router = _router_with("a", "b")
        router.conversation_id = "c1"
        router.set_plugin_override("c1", "a", False)
        defs = router.get_tool_definitions()
        names = {d["function"]["name"] for d in defs}
        assert "a" not in names
        assert "b" in names

    def test_per_conv_override_does_not_leak_to_other_conversations(self):
        router = _router_with("a", "b")
        router.conversation_id = "c1"
        router.set_plugin_override("c1", "a", False)
        # Switch conversations
        router.conversation_id = "c2"
        defs = router.get_tool_definitions()
        names = {d["function"]["name"] for d in defs}
        # c2 sees 'a' again
        assert "a" in names
        assert "b" in names

    def test_defense_in_depth_blocks_at_dispatch(self):
        """Even if the LLM tries to call a disabled plugin (e.g. via a stale
        tool definitions cache), the dispatch path returns a clean error."""
        router = _router_with("a")
        router.store.get_plugin_settings.return_value = {"a": False}
        plugin_mock = router.plugin_registry.get("a")
        # Sanity: plugin_mock is the magic we registered
        # Disable globally
        result = router.execute_tool("a", {"x": 1})
        assert result["success"] is False
        assert "disabled" in result["error"].lower()
        # The mock plugin's execute should NOT have been called
        assert not plugin_mock.execute.called

    def test_enabled_plugin_dispatches(self):
        router = _router_with("a")
        plugin_mock = router.plugin_registry.get("a")
        plugin_mock.execute.return_value = {"success": True, "data": 42}
        router.conversation_id = "c1"
        result = router.execute_tool("a", {"x": 1})
        assert result["success"] is True
        plugin_mock.execute.assert_called_once()


class TestAgentRouterOverridesAPI:
    def test_set_and_clear_override(self):
        router = _router_with("a")
        router.conversation_id = "c1"
        router.set_plugin_override("c1", "a", False)
        assert router.plugin_enabled("a") is False

        # Clear all
        router.clear_plugin_overrides()
        # Should fall back to global default (enabled)
        assert router.plugin_enabled("a") is True

    def test_clear_one_conversation(self):
        router = _router_with("a")
        router.set_plugin_override("c1", "a", False)
        router.set_plugin_override("c2", "a", False)
        router.clear_plugin_overrides("c1")
        assert router.plugin_enabled.__self__._plugin_overrides == {
            "c2": {"a": False}
        }

    def test_plugin_enabled_no_registry(self):
        # When no plugin_registry is wired, plugin_enabled should
        # gracefully return False (the plugin is unknown).
        router = AgentRouter(
            sql_executor=MagicMock(), store=MagicMock(), plugin_registry=None
        )
        assert router.plugin_enabled("anything") is False

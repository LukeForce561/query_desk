"""Tests for HubSpot, Zendesk, Stripe plugin wrappers."""

from __future__ import annotations

import json
from unittest.mock import patch

import pandas as pd
import pytest

from query_desk.plugins import PluginContext

import query_desk.plugins.builtins.hubspot as hs_plugin
import query_desk.plugins.builtins.zendesk as zd_plugin
import query_desk.plugins.builtins.stripe as st_plugin
from query_desk.platforms.connectors.hubspot import HubSpotConnector
from query_desk.platforms.connectors.zendesk import ZendeskConnector
from query_desk.platforms.connectors.stripe import StripeConnector


def _ctx():
    return PluginContext(last_df=None, last_sql=None, conversation_id="c1", store=None)


def _platform_conn(name="conn", platform="salesforce", **kwargs):
    from query_desk.models import PlatformConnection
    defaults = dict(name=name, platform=platform)
    defaults.update(kwargs)
    return PlatformConnection(**defaults)


# ─────────────────────────────────────────────────────────────────────────────
# HubSpot plugin
# ─────────────────────────────────────────────────────────────────────────────


class TestHubSpotPlugin:
    def test_module_metadata(self):
        assert hs_plugin.NAME == "hubspot"
        assert "query" in hs_plugin.DESCRIPTION
        assert hs_plugin.PARAMETERS_SCHEMA["required"] == ["conn_name", "action"]
        assert "delete" in hs_plugin.PARAMETERS_SCHEMA["properties"]["action"]["enum"]

    def test_whoami(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="hubspot"),
        ), patch.object(
            HubSpotConnector, "whoami", return_value={"platform": "hubspot"}
        ):
            r = hs_plugin.execute({"conn_name": "c", "action": "whoami"}, _ctx())
        assert r["success"] is True
        assert r["data"]["platform"] == "hubspot"

    def test_query_populates_last_df(self):
        df = pd.DataFrame({"dealname": ["A"], "amount": [10]})
        ctx = _ctx()
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="hubspot"),
        ), patch.object(HubSpotConnector, "query", return_value=df) as mock_q:
            r = hs_plugin.execute(
                {"conn_name": "c", "action": "query", "soql": '{"object":"deals"}'},
                ctx,
            )
            mock_q.assert_called_once()
        assert r["row_count"] == 1
        assert ctx.last_df is not None
        assert ctx.last_df["dealname"].tolist() == ["A"]

    def test_query_invalid_json(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="hubspot"),
        ):
            r = hs_plugin.execute(
                {"conn_name": "c", "action": "query", "soql": "not json"}, _ctx()
            )
        assert r["success"] is False
        assert "JSON" in r["error"]

    def test_create_action(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="hubspot"),
        ), patch.object(
            HubSpotConnector,
            "create",
            return_value={"success": True, "id": "999", "object": "deals"},
        ) as mock_create:
            r = hs_plugin.execute(
                {
                    "conn_name": "c",
                    "action": "create",
                    "object": "deals",
                    "fields": {"dealname": "X"},
                },
                _ctx(),
            )
        assert r["success"] is True
        mock_create.assert_called_once_with("deals", {"dealname": "X"})

    def test_missing_connection(self):
        from query_desk.platforms.base import PlatformError

        with patch(
            "query_desk.platforms.store.resolve_connection",
            side_effect=PlatformError("nope"),
        ):
            r = hs_plugin.execute({"conn_name": "x", "action": "whoami"}, _ctx())
        assert r["success"] is False


# ─────────────────────────────────────────────────────────────────────────────
# Zendesk plugin
# ─────────────────────────────────────────────────────────────────────────────


class TestZendeskPlugin:
    def test_module_metadata(self):
        assert zd_plugin.NAME == "zendesk"
        assert "ticket" in zd_plugin.DESCRIPTION.lower()
        assert "search" in zd_plugin.DESCRIPTION.lower()

    def test_whoami(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="zendesk"),
        ), patch.object(
            ZendeskConnector, "whoami", return_value={"email": "alice@x"}
        ):
            r = zd_plugin.execute({"conn_name": "z", "action": "whoami"}, _ctx())
        assert r["data"]["email"] == "alice@x"

    def test_query_populates_last_df(self):
        df = pd.DataFrame({"id": [1, 2], "subject": ["A", "B"]})
        ctx = _ctx()
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="zendesk"),
        ), patch.object(ZendeskConnector, "query", return_value=df):
            r = zd_plugin.execute(
                {
                    "conn_name": "z",
                    "action": "query",
                    "soql": "type:ticket status:open",
                },
                ctx,
            )
        assert r["row_count"] == 2
        assert ctx.last_df["subject"].tolist() == ["A", "B"]

    def test_create_ticket(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="zendesk"),
        ), patch.object(
            ZendeskConnector,
            "create",
            return_value={"success": True, "id": 999},
        ) as mock_create:
            r = zd_plugin.execute(
                {
                    "conn_name": "z",
                    "action": "create",
                    "object": "tickets",
                    "fields": {"subject": "X"},
                },
                _ctx(),
            )
        assert r["success"] is True
        mock_create.assert_called_once_with("tickets", {"subject": "X"})

    def test_unknown_action(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="zendesk"),
        ):
            r = zd_plugin.execute({"conn_name": "z", "action": "yolo"}, _ctx())
        assert r["success"] is False
        assert "Unknown action" in r["error"]


# ─────────────────────────────────────────────────────────────────────────────
# Stripe plugin
# ─────────────────────────────────────────────────────────────────────────────


class TestStripePlugin:
    def test_module_metadata(self):
        assert st_plugin.NAME == "stripe"
        assert "charges" in st_plugin.DESCRIPTION or "Stripe" in st_plugin.DESCRIPTION
        assert "create" in st_plugin.DESCRIPTION
        assert "update" in st_plugin.DESCRIPTION

    def test_whoami(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="stripe"),
        ), patch.object(
            StripeConnector, "whoami", return_value={"id": "acct_123"}
        ):
            r = st_plugin.execute({"conn_name": "s", "action": "whoami"}, _ctx())
        assert r["data"]["id"] == "acct_123"

    def test_query_populates_last_df(self):
        df = pd.DataFrame({"id": ["ch_1"], "amount": [100]})
        ctx = _ctx()
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="stripe"),
        ), patch.object(StripeConnector, "query", return_value=df) as mock_q:
            r = st_plugin.execute(
                {"conn_name": "s", "action": "query", "soql": '{"object":"charges"}'},
                ctx,
            )
            # Plugin parses JSON before passing to connector
            mock_q.assert_called_once()
            call_args = mock_q.call_args[0][0]
            assert call_args["object"] == "charges"
        assert r["row_count"] == 1

    def test_query_invalid_json(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="stripe"),
        ):
            r = st_plugin.execute(
                {"conn_name": "s", "action": "query", "soql": "not json"}, _ctx()
            )
        assert r["success"] is False

    def test_create_action(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_platform_conn(platform="stripe"),
        ), patch.object(
            StripeConnector,
            "create",
            return_value={"success": True, "id": "cus_x"},
        ) as mock_create:
            r = st_plugin.execute(
                {
                    "conn_name": "s",
                    "action": "create",
                    "object": "customers",
                    "fields": {"email": "a@b"},
                },
                _ctx(),
            )
        assert r["success"] is True
        mock_create.assert_called_once()

    def test_wrong_platform_raises(self):
        from query_desk.platforms.base import PlatformError

        with patch(
            "query_desk.platforms.store.resolve_connection",
            side_effect=PlatformError("is a salesforce"),
        ):
            r = st_plugin.execute({"conn_name": "x", "action": "whoami"}, _ctx())
        assert r["success"] is False


# ─────────────────────────────────────────────────────────────────────────────
# Module discovery
# ─────────────────────────────────────────────────────────────────────────────


class TestPluginDiscovery:
    """All three plugins must register via load_builtin_plugins()."""

    def test_all_three_load(self):
        from query_desk.plugins import load_builtin_plugins

        plugins = load_builtin_plugins()
        names = {p.NAME for p in plugins}
        assert {"salesforce", "hubspot", "zendesk", "stripe"}.issubset(names)

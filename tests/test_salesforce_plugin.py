"""Tests for `plugins/builtins/salesforce.py` — the LLM-facing wrapper.

Covers all 7 actions (whoami, list_objects, describe, query, create, update,
delete), `last_df` population on query, and error-surfacing on missing
connection / unknown action.
"""

from __future__ import annotations

from unittest.mock import patch

import pandas as pd
import pytest

from query_desk.plugins import PluginContext
from query_desk.platforms.connectors import salesforce as sf_module
from query_desk.platforms.connectors.salesforce import SalesforceConnector

import query_desk.plugins.builtins.salesforce as plugin_module


def _ctx():
    return PluginContext(
        last_df=None, last_sql=None, conversation_id="c1", store=None
    )


def _fake_conn(**overrides):
    from query_desk.models import PlatformConnection

    defaults = dict(name="sf-prod", platform="salesforce")
    defaults.update(overrides)
    return PlatformConnection(**defaults)


class TestSalesforcePluginActions:
    def test_whoami_passes_through(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_fake_conn(),
        ), patch.object(
            SalesforceConnector, "whoami", return_value={"username": "alice"}
        ):
            result = plugin_module.execute({"conn_name": "sf-prod", "action": "whoami"}, _ctx())
        assert result["success"] is True
        assert result["data"]["username"] == "alice"

    def test_list_objects(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_fake_conn(),
        ), patch.object(
            SalesforceConnector,
            "list_objects",
            return_value=[{"name": "Account", "queryable": True}],
        ):
            result = plugin_module.execute(
                {"conn_name": "sf-prod", "action": "list_objects"}, _ctx()
            )
        assert "Account" in [o["name"] for o in result["objects"]]

    def test_describe(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_fake_conn(),
        ), patch.object(
            SalesforceConnector,
            "describe",
            return_value={"object": "Account", "fields": [{"name": "Name"}]},
        ):
            result = plugin_module.execute(
                {"conn_name": "sf-prod", "action": "describe", "object": "Account"}, _ctx()
            )
        assert result["metadata"]["object"] == "Account"

    def test_query_populates_last_df(self):
        ctx = _ctx()
        fake_df = pd.DataFrame({"Id": ["1", "2"], "Email": ["a@x", "b@x"]})
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_fake_conn(),
        ), patch.object(SalesforceConnector, "query", return_value=fake_df):
            result = plugin_module.execute(
                {
                    "conn_name": "sf-prod",
                    "action": "query",
                    "soql": "SELECT Id FROM Account",
                },
                ctx,
            )
        assert result["success"] is True
        assert result["row_count"] == 2
        assert ctx.last_df is not None
        assert ctx.last_df["Id"].tolist() == ["1", "2"]
        # PII column should be masked before reaching LLM
        assert (ctx.last_df["Email"] == "***").all()

    def test_create(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_fake_conn(),
        ), patch.object(
            SalesforceConnector,
            "create",
            return_value={"success": True, "id": "001", "object": "Account"},
        ) as mock_create:
            result = plugin_module.execute(
                {
                    "conn_name": "sf-prod",
                    "action": "create",
                    "object": "Account",
                    "fields": {"Name": "Acme"},
                },
                _ctx(),
            )
        assert result["success"] is True
        mock_create.assert_called_once_with("Account", {"Name": "Acme"})

    def test_update(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_fake_conn(),
        ), patch.object(
            SalesforceConnector,
            "update",
            return_value={"success": True, "id": "001", "updated_fields": ["Name"]},
        ) as mock_update:
            result = plugin_module.execute(
                {
                    "conn_name": "sf-prod",
                    "action": "update",
                    "object": "Account",
                    "record_id": "001",
                    "fields": {"Name": "Acme Inc"},
                },
                _ctx(),
            )
        assert result["success"] is True
        mock_update.assert_called_once_with("Account", "001", {"Name": "Acme Inc"})

    def test_delete(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_fake_conn(),
        ), patch.object(
            SalesforceConnector,
            "delete",
            return_value={"success": True, "id": "001", "deleted": True},
        ) as mock_delete:
            result = plugin_module.execute(
                {
                    "conn_name": "sf-prod",
                    "action": "delete",
                    "object": "Account",
                    "record_id": "001",
                },
                _ctx(),
            )
        assert result["success"] is True
        mock_delete.assert_called_once_with("Account", "001")


class TestSalesforcePluginErrors:
    def test_missing_connection(self):
        from query_desk.platforms.base import PlatformError

        with patch(
            "query_desk.platforms.store.resolve_connection",
            side_effect=PlatformError("Connection not found"),
        ):
            result = plugin_module.execute({"conn_name": "nope", "action": "whoami"}, _ctx())
        assert result["success"] is False
        assert "Connection not found" in result["error"]

    def test_unknown_action(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_fake_conn(),
        ):
            result = plugin_module.execute(
                {"conn_name": "sf-prod", "action": "summon_demons"}, _ctx()
            )
        assert result["success"] is False
        assert "Unknown action" in result["error"]

    def test_connector_exception_caught(self):
        with patch(
            "query_desk.platforms.store.resolve_connection",
            return_value=_fake_conn(),
        ), patch.object(
            SalesforceConnector, "whoami", side_effect=RuntimeError("boom")
        ):
            result = plugin_module.execute({"conn_name": "sf-prod", "action": "whoami"}, _ctx())
        assert result["success"] is False
        assert "boom" in result["error"]


class TestModuleContract:
    """Verify the plugin conforms to the discovery contract (NAME/DESCRIPTION/SCHEMA)."""

    def test_module_metadata(self):
        assert plugin_module.NAME == "salesforce"
        assert "query" in plugin_module.DESCRIPTION
        assert "create" in plugin_module.DESCRIPTION
        assert plugin_module.PARAMETERS_SCHEMA["required"] == ["conn_name", "action"]
        assert "bearer" not in plugin_module.PARAMETERS_SCHEMA["properties"]["action"][
            "enum"
        ]
        assert "delete" in plugin_module.PARAMETERS_SCHEMA["properties"]["action"]["enum"]

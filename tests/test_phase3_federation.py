"""Phase 3 tests — federation: register platform results as DuckDB views."""

from __future__ import annotations

from unittest.mock import patch

import pandas as pd
import pytest
from sqlalchemy import create_engine, text

from query_desk.tools.context import describe_federated_views
from query_desk.tools.sql_executor import SQLExecutor


@pytest.fixture
def local_exec(tmp_home):
    """SQLExecutor with a working `_local` DuckDB engine."""
    exe = SQLExecutor()
    engine = create_engine(f"duckdb:///{tmp_home}/local_cache.duckdb")
    exe.register_engine("_local", f"duckdb:///{tmp_home}/local_cache.duckdb", dialect="duckdb")
    # SQLAlchemy's duckdb dialect uses different URL formatting
    engine.dispose()
    return exe


class TestFederationRegister:
    def test_register_view_creates_table(self, local_exec):
        df = pd.DataFrame({"id": [1, 2, 3], "name": ["a", "b", "c"]})
        view = local_exec.register_federated_view(
            view_name="acc",
            df=df,
            platform="salesforce",
            source_query="SELECT Id, Name FROM Account",
        )
        # Slug is "acc" (already safe)
        assert view == "acc"

        # Verify the view is now queryable
        with local_exec._engines["_local"].connect() as conn:
            result = conn.execute(text('SELECT COUNT(*) FROM "acc"')).scalar()
        assert result == 3

    def test_register_view_slugifies_name(self, local_exec):
        df = pd.DataFrame({"x": [1]})
        view = local_exec.register_federated_view(
            view_name="My Cool View!",
            df=df,
            platform="stripe",
            source_query="SELECT 1",
        )
        # Should be slug-ified to "my_cool_view_"
        assert view.replace("_", "").isalnum()

    def test_register_view_collision_renames(self, local_exec):
        df = pd.DataFrame({"x": [1]})
        v1 = local_exec.register_federated_view(
            view_name="duplicate",
            df=df, platform="p", source_query="q1",
        )
        v2 = local_exec.register_federated_view(
            view_name="duplicate",
            df=df, platform="p", source_query="q2",
        )
        assert v1 == "duplicate"
        assert v2 != v1
        assert v2.startswith("duplicate_")

    def test_register_federated_view_requires_local_engine(self, tmp_home):
        exe = SQLExecutor()
        df = pd.DataFrame({"x": [1]})
        with pytest.raises(ValueError, match="_local"):
            exe.register_federated_view(
                view_name="x", df=df, platform="p", source_query="q"
            )

    def test_list_views(self, local_exec):
        df = pd.DataFrame({"x": [1, 2]})
        local_exec.register_federated_view(
            view_name="a", df=df, platform="p", source_query="q1"
        )
        local_exec.register_federated_view(
            view_name="b", df=df, platform="p", source_query="q2"
        )
        assert set(local_exec.list_federated_views()) == {"a", "b"}

    def test_drop_view(self, local_exec):
        df = pd.DataFrame({"x": [1]})
        local_exec.register_federated_view(
            view_name="tempview", df=df, platform="p", source_query="q"
        )
        assert local_exec.drop_federated_view("tempview") is True
        assert "tempview" not in local_exec.list_federated_views()
        # Double-drop returns False
        assert local_exec.drop_federated_view("tempview") is False

    def test_clear_temp_only(self, local_exec):
        df = pd.DataFrame({"x": [1]})
        local_exec.register_federated_view(
            view_name="temp1", df=df, platform="p", source_query="q1", pinned=False
        )
        local_exec.register_federated_view(
            view_name="pinned1", df=df, platform="p", source_query="q2", pinned=True
        )
        cleared = local_exec.clear_temp_views()
        assert cleared == 1
        assert "temp1" not in local_exec.list_federated_views()
        assert "pinned1" in local_exec.list_federated_views()


class TestFederationDescribe:
    def test_describe_empty(self):
        assert describe_federated_views([]) == ""

    def test_describe_one_view(self):
        info = [{
            "name": "sf_accounts",
            "row_count": 100,
            "platform": "salesforce",
            "columns": ["Id", "Name", "Industry"],
        }]
        out = describe_federated_views(info)
        assert "sf_accounts" in out
        assert "100" in out
        assert "salesforce" in out
        assert "Id, Name, Industry" in out

    def test_describe_truncates_columns(self):
        info = [{
            "name": "wide",
            "row_count": 5,
            "platform": "stripe",
            "columns": [f"col_{i}" for i in range(20)],
        }]
        out = describe_federated_views(info)
        assert "..." in out
        # Should show first 8 then "..."
        first_eight = [f"col_{i}" for i in range(8)]
        last = first_eight[-1]
        assert last in out


class TestFederationPlugin:
    """The salesforce plugin's `pin_to_federation` action materializes results."""

    def test_pin_creates_view(self, tmp_home):
        from unittest.mock import MagicMock

        # Set up: SQLExecutor with _local engine
        from query_desk.platforms.federation import set_active_executor
        from query_desk.plugins.builtins import salesforce as plugin_module

        exe = SQLExecutor()
        exe.register_engine(
            "_local", f"duckdb:///{tmp_home}/local_cache.duckdb", dialect="duckdb"
        )
        set_active_executor(exe)

        df = pd.DataFrame({"id": [1, 2], "name": ["x", "y"]})
        conn = MagicMock()
        conn.platform = "salesforce"
        with patch(
            "query_desk.platforms.store.resolve_connection", return_value=conn
        ), patch.object(SalesforceConnector := __import__(
            "query_desk.platforms.connectors.salesforce",
            fromlist=["SalesforceConnector"],
        ).SalesforceConnector, "query", return_value=df):
            plugin_module.execute(
                {
                    "conn_name": "sf",
                    "action": "query",
                    "soql": "SELECT Id FROM Account",
                    "pin_to_federation": True,
                    "view_name": "acc_view",
                },
                MagicMock(),
            )

        assert "acc_view" in exe.list_federated_views()

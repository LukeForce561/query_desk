"""Phase 2 tests — scheduled `platform_query` jobs."""

from __future__ import annotations

import json
from unittest.mock import patch

import pandas as pd
import pytest

from query_desk.models import JobConfig, PlatformConnection
from query_desk.platforms.store import set_active_store
from query_desk.scheduler.job_manager import run_platform_query_job


def _platform_conn():
    return PlatformConnection(
        name="sf-prod",
        platform="salesforce",
        instance_url="https://acme.my.salesforce.com",
        api_version="v60.0",
        auth_kind="access_token",
        extra={"token": "t"},
    )


@pytest.fixture(autouse=True)
def _stub_keyring_for_jobs(monkeypatch):
    """Patch platform keyring writes/reads so the OS keyring is never
    touched during job tests (which would block on a system dialog).
    """
    monkeypatch.setattr(
        "query_desk.db._platform_keyring_set", lambda key, value: True
    )
    monkeypatch.setattr(
        "query_desk.db._platform_keyring_get", lambda key: None
    )
    monkeypatch.setattr(
        "query_desk.db._platform_keyring_delete", lambda key: True
    )


class TestPlatformQueryJob:
    def _add_job(self, store, *, job_type="platform_query", payload="SELECT Id FROM Account"):
        """NOTE: tests in this class monkeypatch the platform keyring to
        avoid blocking on the OS keyring dialog. The pre-existing
        fixtures already monkeypatch HOME, but on macOS the keyring is
        system-wide and would still try to open a system prompt.
        """
        cfg = JobConfig(
            name="test-platform-job",
            job_type=job_type,
            schedule="*/30 * * * *",
            connection_name="sf-prod",
            sql=payload,
        )
        import datetime as _dt
        now = _dt.datetime.now().isoformat()
        store._conn.execute(
            "INSERT INTO job_configs (id, name, job_type, schedule, connection_name, sql, target_table, rest_url, enabled, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cfg.id, cfg.name, cfg.job_type, cfg.schedule,
                cfg.connection_name, cfg.sql, None, None, True, now,
            ),
        )
        return cfg

    def test_runs_salesforce_query(self, tmp_store):
        with patch("query_desk.platforms.store.set_active_store") as mock_set:
            # The job threads its own ConversationStore path; we just patch
            # resolve_connection directly so the dispatcher finds our conn.
            set_active_store(tmp_store)
            tmp_store.save_platform_connection(_platform_conn(), token="t")
            self._add_job(tmp_store)
            configs = tmp_store.list_job_configs()
            job_id = next(c["id"] for c in configs if c["name"] == "test-platform-job")

            fake_df = pd.DataFrame({"Id": ["001", "002"]})

            with patch(
                "query_desk.platforms.connectors.salesforce.SalesforceConnector.query",
                return_value=fake_df,
            ) as mock_q:
                result = run_platform_query_job(job_id, store_path=str(tmp_store.db_path))
            assert result["success"] is True
            assert result["rows"] == 2
            mock_q.assert_called_once()

    def test_missing_connection_fails(self, tmp_store):
        set_active_store(tmp_store)
        # Don't save the platform connection — the job should fail gracefully.
        self._add_job(tmp_store)
        configs = tmp_store.list_job_configs()
        job_id = next(c["id"] for c in configs if c["name"] == "test-platform-job")

        result = run_platform_query_job(job_id, store_path=str(tmp_store.db_path))
        assert result["success"] is False
        assert "error" in result

    def test_missing_job_returns_error(self, tmp_store):
        # Add a fake platform conn so we don't fail on that first
        set_active_store(tmp_store)
        tmp_store.save_platform_connection(_platform_conn(), token="t")
        # Run for a non-existent job_id
        result = run_platform_query_job("nonexistent-id", store_path=str(tmp_store.db_path))
        assert result["success"] is False
        assert "not found" in result["error"]

    def test_dispatch_routes_platform_query(self, tmp_store):
        """_dispatch_job should route job_type='platform_query' to the new runner."""
        from query_desk.scheduler.job_manager import _dispatch_job

        set_active_store(tmp_store)
        tmp_store.save_platform_connection(_platform_conn(), token="t")
        self._add_job(tmp_store, job_type="platform_query")
        configs = tmp_store.list_job_configs()
        job_id = next(c["id"] for c in configs if c["name"] == "test-platform-job")

        with patch(
            "query_desk.scheduler.job_manager.run_platform_query_job",
            return_value={"success": True, "rows": 1},
        ) as mock_run:
            result = _dispatch_job(job_id, store_path=str(tmp_store.db_path))
        assert mock_run.called
        assert result["success"] is True

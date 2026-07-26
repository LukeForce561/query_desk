"""Scheduler regression tests.

Targets: SQL/REST job dispatch, retry backoff, audit emission, run history
persistence, and the (currently broken) ``_dispatch_job`` import bug.
"""

from __future__ import annotations

import pytest
import responses

from query_desk.scheduler.job_manager import (
    _RETRY_DELAYS,
    JobManager,
    _dispatch_job,
    _schedule_retry,
    run_rest_job,
    run_sql_job,
)

# ---------------------------------------------------------------------------
# SCH-001 — JobManager constructs and starts a BackgroundScheduler
# ---------------------------------------------------------------------------


class TestJobManagerLifecycle:
    def test_constructs(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        try:
            assert jm.scheduler is not None
            assert jm.scheduler.running
        finally:
            jm.shutdown()

    def test_shutdown_idempotent_safe(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        jm.shutdown()
        # Should not raise on second shutdown
        try:
            jm.shutdown()
        except Exception:
            pytest.fail("Second shutdown raised")


# ---------------------------------------------------------------------------
# SCH-002 / SCH-003 — add_sql_job / add_rest_job register cron jobs
# ---------------------------------------------------------------------------


class TestJobRegistration:
    def test_add_sql_job(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        try:
            jm.add_sql_job(
                "j1",
                "test sql",
                "0 * * * *",
                connection_name="_local",
                sql="SELECT 1",
            )
            ids = [j["id"] for j in jm.get_jobs()]
            assert "j1" in ids
        finally:
            jm.shutdown()

    def test_add_rest_job(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        try:
            jm.add_rest_job("j2", "test rest", "0 * * * *", rest_url="http://x")
            ids = [j["id"] for j in jm.get_jobs()]
            assert "j2" in ids
        finally:
            jm.shutdown()

    def test_invalid_cron_raises(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        try:
            with pytest.raises(Exception):
                jm.add_sql_job("bad", "x", "NOT A CRON", "_local", "SELECT 1")
        finally:
            jm.shutdown()


# ---------------------------------------------------------------------------
# SCH-012 / SCH-013 — pause / resume / remove with unknown id
# ---------------------------------------------------------------------------


class TestJobManagement:
    def test_remove_unknown_job_no_crash(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        try:
            jm.remove_job("never-existed")  # must not raise
            jm.pause_job("never-existed")
            jm.resume_job("never-existed")
            jm.run_job_now("never-existed")
        finally:
            jm.shutdown()

    def test_remove_real_job(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        try:
            jm.add_sql_job("rem", "x", "0 * * * *", "_local", "SELECT 1")
            assert any(j["id"] == "rem" for j in jm.get_jobs())
            jm.remove_job("rem")
            assert not any(j["id"] == "rem" for j in jm.get_jobs())
        finally:
            jm.shutdown()


# ---------------------------------------------------------------------------
# SCH-005 / SCH-006 / SCH-007 — run_sql_job happy path + safety + write-back
# ---------------------------------------------------------------------------


class TestRunSqlJob:
    def _setup_local(self, tmp_home):
        """Create _local connection pointing at a DuckDB file with a 't' table."""
        import duckdb

        local_path = tmp_home / "local.duckdb"
        con = duckdb.connect(str(local_path))
        con.execute("CREATE TABLE t (a INTEGER)")
        con.execute("INSERT INTO t VALUES (1), (2), (3)")
        con.close()
        return local_path

    def test_sql_job_success(self, tmp_home, tmp_store):
        local_path = self._setup_local(tmp_home)
        tmp_store.add_connection(
            Connection(
                name="_local",
                dialect="duckdb",
                connection_string=f"duckdb:///{local_path}",
            )
        )
        tmp_store.save_job_config("j1", "sql1", "sql", "0 * * * *", "_local", "SELECT * FROM t")

        result = run_sql_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is True
        assert result["rows"] == 3
        assert result["columns"] == ["a"]
        assert "a" in result["preview"]

        # Audit + run history recorded
        audit = tmp_store.list_query_audit(connection="_local")
        assert len(audit) == 1
        assert audit[0]["source"] == "job"

        runs = tmp_store.list_job_runs(job_id="j1")
        assert len(runs) == 1
        assert runs[0]["success"] is True

    def test_sql_job_safety_blocks_drop(self, tmp_home, tmp_store):
        local_path = self._setup_local(tmp_home)
        tmp_store.add_connection(
            Connection(
                name="_local",
                dialect="duckdb",
                connection_string=f"duckdb:///{local_path}",
            )
        )
        tmp_store.save_job_config(
            "j1",
            "evil",
            "sql",
            "0 * * * *",
            "_local",
            "DROP TABLE t",
        )
        result = run_sql_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is False
        assert (
            "safety" in (result["error"] or "").lower()
            or "blocked" in (result["error"] or "").lower()
        )

    def test_sql_job_unknown_connection(self, tmp_home, tmp_store):
        tmp_store.save_job_config(
            "j1",
            "x",
            "sql",
            "0 * * * *",
            "ghost",
            "SELECT 1",
        )
        result = run_sql_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is False
        assert "ghost" in (result["error"] or "")

    def test_sql_job_empty_sql(self, tmp_home, tmp_store):
        local_path = self._setup_local(tmp_home)
        tmp_store.add_connection(
            Connection(
                name="_local",
                dialect="duckdb",
                connection_string=f"duckdb:///{local_path}",
            )
        )
        tmp_store.save_job_config("j1", "x", "sql", "0 * * * *", "_local", "  ")
        result = run_sql_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is False
        assert "empty" in (result["error"] or "").lower()

    def test_sql_job_write_back_to_target_table(self, tmp_home, tmp_store):
        local_path = self._setup_local(tmp_home)
        tmp_store.add_connection(
            Connection(
                name="_local",
                dialect="duckdb",
                connection_string=f"duckdb:///{local_path}",
            )
        )
        tmp_store.save_job_config(
            "j1",
            "x",
            "sql",
            "0 * * * *",
            "_local",
            "SELECT * FROM t",
            target_table="results_archive",
        )
        result = run_sql_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is True

        # Confirm rows appended to target table
        import duckdb

        con = duckdb.connect(str(local_path), read_only=True)
        rows = con.execute("SELECT * FROM results_archive").fetchall()
        con.close()
        assert len(rows) == 3

    def test_sql_job_unknown_id(self, tmp_home, tmp_store):
        result = run_sql_job("never-existed", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is False


# ---------------------------------------------------------------------------
# SCH-008 — run_rest_job happy path + error
# ---------------------------------------------------------------------------


class TestRunRestJob:
    @responses.activate
    def test_rest_job_json_list(self, tmp_home, tmp_store):
        responses.add(
            responses.GET,
            "https://api.example.com/items",
            json=[{"id": 1}, {"id": 2}, {"id": 3}],
            status=200,
        )
        tmp_store.save_job_config(
            "j1",
            "rest1",
            "rest",
            "0 * * * *",
            rest_url="https://api.example.com/items",
        )
        result = run_rest_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is True
        assert result["rows"] == 3

    @responses.activate
    def test_rest_job_4xx(self, tmp_home, tmp_store):
        responses.add(
            responses.GET,
            "https://api.example.com/items",
            status=404,
            body="not found",
        )
        tmp_store.save_job_config(
            "j1",
            "rest1",
            "rest",
            "0 * * * *",
            rest_url="https://api.example.com/items",
        )
        result = run_rest_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is False
        assert "404" in (result["error"] or "")

    def test_rest_job_empty_url(self, tmp_home, tmp_store):
        tmp_store.save_job_config("j1", "rest1", "rest", "0 * * * *", rest_url="")
        result = run_rest_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is False
        assert "empty" in (result["error"] or "").lower()

    def test_rest_job_unknown_id(self, tmp_home, tmp_store):
        result = run_rest_job("never-existed", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is False


# ---------------------------------------------------------------------------
# SCH-004 — _dispatch_job routes by job_type
# ---------------------------------------------------------------------------


class TestDispatchJob:
    def test_routes_sql(self, tmp_home, tmp_store):
        # Set up a simple _local
        import duckdb

        local_path = tmp_home / "local.duckdb"
        con = duckdb.connect(str(local_path))
        con.execute("CREATE TABLE t (a INTEGER)")
        con.execute("INSERT INTO t VALUES (42)")
        con.close()
        tmp_store.add_connection(
            Connection(
                name="_local",
                dialect="duckdb",
                connection_string=f"duckdb:///{local_path}",
            )
        )
        tmp_store.save_job_config("j1", "x", "sql", "0 * * * *", "_local", "SELECT * FROM t")
        result = _dispatch_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is True
        assert result["rows"] == 1

    @responses.activate
    def test_routes_rest(self, tmp_home, tmp_store):
        responses.add(
            responses.GET,
            "https://api.example.com/x",
            json=[{"a": 1}],
            status=200,
        )
        tmp_store.save_job_config(
            "j1",
            "x",
            "rest",
            "0 * * * *",
            rest_url="https://api.example.com/x",
        )
        result = _dispatch_job("j1", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is True

    def test_unknown_id(self, tmp_home, tmp_store):
        result = _dispatch_job("never-existed", store_path=str(tmp_home / "store.duckdb"))
        assert result["success"] is False
        assert "not found" in (result["error"] or "").lower()


# ---------------------------------------------------------------------------
# SCH-009 — retry backoff sequence
# ---------------------------------------------------------------------------


class TestRetryBackoff:
    def test_retry_delays_sequence(self):
        assert _RETRY_DELAYS == [60, 300, 900]


class TestRetryScheduling:
    def test_no_scheduler_no_retry(self, tmp_home, tmp_store):
        """Without a JobManager instance, retry scheduling is a no-op."""
        # No scheduler → returns silently
        _schedule_retry("j1", str(tmp_home / "store.duckdb"), 0, "x")

    def test_max_retries_no_scheduling(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        try:
            # retry_count = 3 (≥ len(_RETRY_DELAYS)) → no-op
            _schedule_retry("j1", str(tmp_home / "store.duckdb"), 3, "x")
            # Nothing should have been scheduled
            assert all(not j["id"].startswith("j1_retry_") for j in jm.get_jobs())
        finally:
            jm.shutdown()

    def test_retry_scheduled_under_max(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        try:
            _schedule_retry("j1", str(tmp_home / "store.duckdb"), 0, "x")
            jobs = jm.get_jobs()
            retry_jobs = [j for j in jobs if "j1_retry_" in j["id"]]
            assert len(retry_jobs) == 1
        finally:
            jm.shutdown()


# ---------------------------------------------------------------------------
# SCH-014 — shutdown works
# ---------------------------------------------------------------------------


class TestShutdown:
    def test_shutdown_stops_scheduler(self, tmp_home):
        jm = JobManager(
            db_path=str(tmp_home / "jobs.db"),
            store_path=str(tmp_home / "store.duckdb"),
        )
        assert jm.scheduler.running
        jm.shutdown()
        assert not jm.scheduler.running


# Helper: Connection model import (avoid circular import at top)
from query_desk.models import Connection  # noqa: E402

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import requests
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from query_desk.db import ConversationStore

logger = logging.getLogger(__name__)

DEFAULT_DB_DIR = Path.home() / ".querydesk"
STORE_PATH = str(DEFAULT_DB_DIR / "store.duckdb")

_JOB_RESULTS: dict[str, dict[str, Any]] = {}  # module-level, written by APScheduler jobs
_SCHEDULER: BackgroundScheduler | None = None  # set by JobManager for retry scheduling

_RETRY_DELAYS = [60, 300, 900]  # seconds between retry attempts


# ── Job functions (module-level for APScheduler pickle compat) ──────────


def _record_job_run(
    store, run_id, job_id, job_name, success, error, rows, duration_ms, retry_count
):
    try:
        store.record_job_run(
            run_id,
            job_id,
            job_name,
            success=success,
            error=error,
            rows=rows,
            duration_ms=duration_ms,
            retry_count=retry_count,
        )
    except Exception:
        logger.exception("Failed to record job run %s", run_id)


def _schedule_retry(job_id: str, store_path: str, retry_count: int, job_name: str):
    if retry_count >= len(_RETRY_DELAYS) or _SCHEDULER is None:
        return
    from apscheduler.triggers.date import DateTrigger

    delay = _RETRY_DELAYS[retry_count]
    next_run = datetime.now() + pd.Timedelta(seconds=delay)
    try:
        _SCHEDULER.add_job(
            func=_dispatch_job,
            trigger=DateTrigger(run_date=next_run),
            id=f"{job_id}_retry_{retry_count + 1}_{uuid.uuid4().hex[:8]}",
            name=f"Retry {job_name}",
            kwargs={"job_id": job_id, "store_path": store_path, "retry_count": retry_count + 1},
            replace_existing=False,
            max_instances=1,
        )
        logger.info("Scheduled retry %s for job %s in %ss", retry_count + 1, job_id, delay)
    except Exception as e:
        logger.warning("Failed to schedule retry for job %s: %s", job_id, e)


def _dispatch_job(
    job_id: str, store_path: str = STORE_PATH, retry_count: int = 0
) -> dict[str, Any]:
    """Dispatch to the correct job runner based on the stored job_type."""
    store = ConversationStore(store_path)
    configs = store.list_job_configs()
    cfg = next((c for c in configs if c["id"] == job_id), None)
    if not cfg:
        store._conn.close()
        return {"success": False, "error": "Job config not found"}
    job_type = cfg.get("job_type", "sql")
    if job_type == "rest":
        return run_rest_job(job_id, store_path=store_path, retry_count=retry_count)
    if job_type == "platform_query":
        return run_platform_query_job(job_id, store_path=store_path, retry_count=retry_count)
    return run_sql_job(job_id, store_path=store_path, retry_count=retry_count)


def run_rest_job(job_id: str, store_path: str = STORE_PATH, retry_count: int = 0) -> dict[str, Any]:
    """Execute a REST API job. Called by APScheduler in a background thread."""
    import time
    import uuid

    from query_desk.db import ConversationStore

    store = ConversationStore(store_path)
    configs = store.list_job_configs()
    cfg = next((c for c in configs if c["id"] == job_id), None)
    run_id = str(uuid.uuid4())
    job_name = cfg.get("name", job_id) if cfg else job_id
    if not cfg:
        msg = f"Job config {job_id} not found"
        logger.error(msg)
        result = {"success": False, "error": msg}
        _JOB_RESULTS[job_id] = result
        store.record_job_run(run_id, job_id, job_name, success=False, error=msg)
        store._conn.close()
        return result

    success = False
    error = None
    rows = 0
    response_preview = ""
    url = cfg.get("rest_url", "")
    t0 = time.perf_counter()

    try:
        if not url:
            raise ValueError("REST URL is empty")
        resp = requests.get(url, timeout=60)
        resp.raise_for_status()
        try:
            data = resp.json()
            if isinstance(data, list):
                rows = len(data)
                response_preview = json.dumps(data[:5], indent=2)
            else:
                response_preview = json.dumps(data, indent=2)[:1000]
        except Exception:
            response_preview = resp.text[:1000]
        success = True
    except Exception as e:
        error = str(e)
        logger.error("REST job %s failed: %s", cfg.get("name", job_id), e, exc_info=True)

    duration_ms = int((time.perf_counter() - t0) * 1000)
    _record_job_run(store, run_id, job_id, job_name, success, error, rows, duration_ms, retry_count)
    store._conn.close()

    result = {
        "success": success,
        "rows": rows,
        "error": error,
        "ran_at": datetime.now().isoformat(),
        "retry_count": retry_count,
        "preview": response_preview,
    }
    _JOB_RESULTS[job_id] = result

    if not success:
        _schedule_retry(job_id, store_path, retry_count, job_name)

    logger.info("REST job %s completed: success=%s rows=%d", cfg.get("name", job_id), success, rows)
    return result


def run_sql_job(job_id: str, store_path: str = STORE_PATH, retry_count: int = 0) -> dict[str, Any]:
    """Execute a SQL job. Called by APScheduler in a background thread."""
    import time
    import uuid

    from sqlalchemy import create_engine

    from query_desk.db import ConversationStore
    from query_desk.tools.connection_manager import ConnectionManager

    store = ConversationStore(store_path)
    configs = store.list_job_configs()
    cfg = next((c for c in configs if c["id"] == job_id), None)
    run_id = str(uuid.uuid4())
    job_name = cfg.get("name", job_id) if cfg else job_id
    if not cfg:
        msg = f"Job config {job_id} not found"
        logger.error(msg)
        result = {"success": False, "error": msg}
        _JOB_RESULTS[job_id] = result
        store.record_job_run(run_id, job_id, job_name, success=False, error=msg)
        store._conn.close()
        return result

    success = False
    error = None
    rows = 0
    result_df: pd.DataFrame | None = None
    engine = None
    sql = cfg.get("sql", "")
    conn_name = cfg.get("connection_name", "_local")
    t0 = time.perf_counter()

    try:
        conns = store.list_connections()
        conn_cfg = next((c for c in conns if c.name == conn_name), None)
        if not conn_cfg:
            raise ValueError(f"Connection '{conn_name}' not found")

        normalized = ConnectionManager.normalize_url(conn_cfg.connection_string, conn_cfg.dialect)
        engine = create_engine(normalized)

        if not sql.strip():
            raise ValueError("SQL query is empty")

        from query_desk.tools.safety import validate_read_only

        ok, verr = validate_read_only(sql)
        if not ok:
            raise ValueError(f"Job SQL rejected by safety check: {verr}")

        result_df = pd.read_sql(sql, engine)
        rows = len(result_df)

        target = cfg.get("target_table")
        if target and not result_df.empty:
            result_df.to_sql(target, engine, if_exists="append", index=False)

        success = True

    except Exception as e:
        error = str(e)
        logger.error("Job %s failed: %s", cfg.get("name", job_id), e, exc_info=True)

    finally:
        duration_ms = int((time.perf_counter() - t0) * 1000)
        if engine is not None:
            engine.dispose()
        # Audit-log the job's SQL regardless of success/failure
        try:
            store.log_query(
                connection=conn_name,
                sql=sql,
                conversation_id=None,
                source="job",
                row_count=rows,
                duration_ms=duration_ms,
                success=success,
                error=error,
            )
        except Exception:
            pass
        # Persist run history
        _record_job_run(
            store, run_id, job_id, job_name, success, error, rows, duration_ms, retry_count
        )
        store._conn.close()

    result: dict[str, Any] = {
        "success": success,
        "rows": rows,
        "error": error,
        "ran_at": datetime.now().isoformat(),
        "retry_count": retry_count,
    }

    if success and result_df is not None:
        result["columns"] = list(result_df.columns)
        result["preview"] = result_df.head(5).to_string()

    _JOB_RESULTS[job_id] = result

    if not success:
        _schedule_retry(job_id, store_path, retry_count, job_name)

    logger.info("Job %s completed: success=%s rows=%d", cfg.get("name", job_id), job_id, rows)
    return result


def run_platform_query_job(
    job_id: str, store_path: str = STORE_PATH, retry_count: int = 0
) -> dict[str, Any]:
    """Execute a platform query job (e.g. Salesforce SOQL, HubSpot search).

    Job config fields used:
        - `connection_name`: registered PlatformConnection name
        - `soql` (or any platform-native payload string): the query/expression
        - `target_table`: optional DuckDB table to append results into

    Runs the query against the named platform connection and optionally
    materializes into DuckDB for downstream consumption (Phase 3 federation).
    """
    import time as _time
    import uuid as _uuid

    from sqlalchemy import create_engine as _ce

    from query_desk.db import ConversationStore as _Store
    from query_desk.platforms.store import resolve_connection

    store = _Store(store_path)
    configs = store.list_job_configs()
    cfg = next((c for c in configs if c["id"] == job_id), None)
    run_id = str(_uuid.uuid4())
    job_name = cfg.get("name", job_id) if cfg else job_id
    if not cfg:
        msg = f"Job config {job_id} not found"
        result = {"success": False, "error": msg}
        _JOB_RESULTS[job_id] = result
        store.record_job_run(run_id, job_id, job_name, success=False, error=msg)
        store._conn.close()
        return result

    success = False
    error = None
    rows = 0
    t0 = _time.perf_counter()
    result_df: pd.DataFrame | None = None
    conn_name = cfg.get("connection_name", "")
    payload = cfg.get("soql") or cfg.get("sql") or ""
    target_table = cfg.get("target_table")
    engine = None

    try:
        if not conn_name:
            raise ValueError("connection_name is required for platform_query jobs")
        conn = resolve_connection(conn_name)
        platform = conn.platform
        # Lazy import the right connector class
        if platform == "salesforce":
            from query_desk.platforms.connectors.salesforce import SalesforceConnector
            sf = SalesforceConnector(conn)
            result_df = sf.query(payload)
        elif platform == "hubspot":
            from query_desk.platforms.connectors.hubspot import HubSpotConnector
            import json as _json
            hs = HubSpotConnector(conn)
            result_df = hs.query(_json.loads(payload))
        elif platform == "zendesk":
            from query_desk.platforms.connectors.zendesk import ZendeskConnector
            zd = ZendeskConnector(conn)
            result_df = zd.query(payload)
        elif platform == "stripe":
            from query_desk.platforms.connectors.stripe import StripeConnector
            import json as _json
            st = StripeConnector(conn)
            result_df = st.query(_json.loads(payload))
        else:
            raise ValueError(f"Unsupported platform for jobs: {platform}")

        rows = len(result_df)

        # Materialize into local DuckDB if target_table is set
        if target_table and rows > 0:
            engine = _ce(f"duckdb:///{store_path}")
            result_df.to_sql(target_table, engine, if_exists="replace", index=False)

        success = True

    except Exception as e:
        error = str(e)
        logger.error(
            "Platform job %s failed: %s", cfg.get("name", job_id), e, exc_info=True
        )

    finally:
        duration_ms = int((_time.perf_counter() - t0) * 1000)
        if engine is not None:
            engine.dispose()
        try:
            store.log_query(
                connection=conn_name,
                sql=f"[platform_query:{conn.platform}] {payload[:200]}",
                conversation_id=None,
                source="job",
                row_count=rows,
                duration_ms=duration_ms,
                success=success,
                error=error,
            )
        except Exception:
            pass
        _record_job_run(
            store, run_id, job_id, job_name, success, error, rows, duration_ms, retry_count
        )
        store._conn.close()

    result: dict[str, Any] = {
        "success": success,
        "rows": rows,
        "error": error,
        "ran_at": datetime.now().isoformat(),
        "retry_count": retry_count,
        "connection": conn_name,
        "platform": cfg.get("job_type"),
    }
    if success and result_df is not None:
        result["columns"] = list(result_df.columns)
    _JOB_RESULTS[job_id] = result

    if not success:
        _schedule_retry(job_id, store_path, retry_count, job_name)

    logger.info(
        "Platform job %s completed: success=%s rows=%d",
        cfg.get("name", job_id), success, rows,
    )
    return result


_SCHEDULE_PRESETS: dict[str, str] = {
    "Every hour": "0 * * * *",
    "Every 6 hours": "0 */6 * * *",
    "Daily at midnight": "0 0 * * *",
    "Daily at 9am": "0 9 * * *",
    "Weekly (Mon 9am)": "0 9 * * 1",
    "Custom (cron)": "",
}

_PRESET_NAMES = list(_SCHEDULE_PRESETS.keys())


# ── Job Manager ─────────────────────────────────────────────────────────


class JobManager:
    def __init__(self, db_path: str | None = None, store_path: str | None = None):
        if db_path is None:
            DEFAULT_DB_DIR.mkdir(parents=True, exist_ok=True)
            db_path = str(DEFAULT_DB_DIR / "jobs.db")
        else:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.store_path = store_path or STORE_PATH
        jobstore = SQLAlchemyJobStore(url=f"sqlite:///{db_path}")
        self.scheduler = BackgroundScheduler(jobstores={"default": jobstore})
        global _SCHEDULER
        _SCHEDULER = self.scheduler
        self.scheduler.start()

    def add_sql_job(
        self,
        job_id: str,
        name: str,
        cron_schedule: str,
        connection_name: str,
        sql: str,
        target_table: str | None = None,
    ):
        trigger = CronTrigger.from_crontab(cron_schedule)
        self.scheduler.add_job(
            func=_dispatch_job,
            trigger=trigger,
            id=job_id,
            name=name,
            kwargs={"job_id": job_id, "store_path": self.store_path},
            replace_existing=True,
        )
        logger.info(
            "Scheduled SQL job '%s' cron='%s' conn='%s'", name, cron_schedule, connection_name
        )

    def add_rest_job(self, job_id: str, name: str, cron_schedule: str, rest_url: str):
        trigger = CronTrigger.from_crontab(cron_schedule)
        self.scheduler.add_job(
            func=_dispatch_job,
            trigger=trigger,
            id=job_id,
            name=name,
            kwargs={"job_id": job_id, "store_path": self.store_path},
            replace_existing=True,
        )
        logger.info("Scheduled REST job '%s' cron='%s' url='%s'", name, cron_schedule, rest_url)

    def remove_job(self, job_id: str):
        try:
            self.scheduler.remove_job(job_id)
        except Exception as e:
            logger.warning("Failed to remove job %s: %s", job_id, e)

    def pause_job(self, job_id: str):
        try:
            self.scheduler.pause_job(job_id)
        except Exception as e:
            logger.warning("Failed to pause job %s: %s", job_id, e)

    def resume_job(self, job_id: str):
        try:
            self.scheduler.resume_job(job_id)
        except Exception as e:
            logger.warning("Failed to resume job %s: %s", job_id, e)

    def run_job_now(self, job_id: str):
        try:
            self.scheduler.modify_job(job_id, next_run_time=datetime.now())
        except Exception as e:
            logger.warning("Failed to run job %s now: %s", job_id, e)

    def get_jobs(self) -> list[dict[str, Any]]:
        jobs = []
        for job in self.scheduler.get_jobs():
            jobs.append(
                {
                    "id": job.id,
                    "name": job.name,
                    "next_run": str(job.next_run_time) if job.next_run_time else "Paused",
                    "trigger": str(job.trigger),
                }
            )
        return jobs

    def get_result(self, job_id: str) -> dict[str, Any] | None:
        raw = _JOB_RESULTS.get(job_id)
        if raw is not None:
            return {**raw, "cached_at": datetime.now().isoformat()}
        return None

    def get_all_results(self) -> dict[str, dict[str, Any]]:
        now = datetime.now().isoformat()
        return {jid: {**r, "cached_at": now} for jid, r in _JOB_RESULTS.items()}

    def shutdown(self):
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

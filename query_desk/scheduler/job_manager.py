from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore

logger = logging.getLogger(__name__)

DEFAULT_DB_DIR = Path.home() / ".querydesk"


class JobManager:
    def __init__(self, db_path: str | None = None):
        if db_path is None:
            DEFAULT_DB_DIR.mkdir(parents=True, exist_ok=True)
            db_path = str(DEFAULT_DB_DIR / "jobs.db")
        else:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        jobstore = SQLAlchemyJobStore(url=f"sqlite:///{db_path}")
        self.scheduler = BackgroundScheduler(jobstores={"default": jobstore})
        self.scheduler.start()
        self._job_results: dict[str, dict[str, Any]] = {}

    def add_job(self, job_id: str, name: str, cron_schedule: str, func, **kwargs):
        trigger = CronTrigger.from_crontab(cron_schedule)
        self.scheduler.add_job(
            func=func,
            trigger=trigger,
            id=job_id,
            name=name,
            kwargs=kwargs,
            replace_existing=True,
        )
        logger.info(f"Scheduled job '{name}' with cron '{cron_schedule}'")

    def remove_job(self, job_id: str):
        try:
            self.scheduler.remove_job(job_id)
        except Exception as e:
            logger.warning(f"Failed to remove job {job_id}: {e}")

    def pause_job(self, job_id: str):
        try:
            self.scheduler.pause_job(job_id)
        except Exception as e:
            logger.warning(f"Failed to pause job {job_id}: {e}")

    def resume_job(self, job_id: str):
        try:
            self.scheduler.resume_job(job_id)
        except Exception as e:
            logger.warning(f"Failed to resume job {job_id}: {e}")

    def run_job_now(self, job_id: str):
        try:
            self.scheduler.modify_job(job_id, next_run_time=datetime.now())
        except Exception as e:
            logger.warning(f"Failed to run job {job_id} now: {e}")

    def get_jobs(self) -> list[dict[str, Any]]:
        jobs = []
        for job in self.scheduler.get_jobs():
            jobs.append({
                "id": job.id,
                "name": job.name,
                "next_run": str(job.next_run_time) if job.next_run_time else "Paused",
                "trigger": str(job.trigger),
            })
        return jobs

    def record_result(self, job_id: str, success: bool, message: str = ""):
        self._job_results[job_id] = {
            "success": success,
            "message": message,
            "timestamp": datetime.now().isoformat(),
        }

    def get_result(self, job_id: str) -> dict[str, Any] | None:
        return self._job_results.get(job_id)

    def shutdown(self):
        self.scheduler.shutdown(wait=False)

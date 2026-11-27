"""Celery tasks for agentic research. Tasks are idempotent: the service treats a repeated delivery of a finished run as a no-op."""
from __future__ import annotations

from datetime import UTC, datetime

from app.services.agentic_automation import due_schedule_ids, execute_schedule
from app.services.agentic_runtime import make_service
from app.workers.celery_app import celery_app
from finsight.agentic.repository import DbAutonomyStore
from finsight.core.config import get_settings
from finsight.infrastructure.database.session import SessionLocal


@celery_app.task(name="finsight.agentic.run", autoretry_for=(), acks_late=True)
def run_research(run_id: str) -> dict:
    """Executes (or resumes from its last checkpoint) one research run. Failures are recorded on the run before being re-raised."""
    return make_service().execute(run_id)


@celery_app.task(name="finsight.agentic.run_schedule", autoretry_for=(), acks_late=True)
def run_schedule(schedule_id: str) -> dict:
    with SessionLocal() as db:
        return execute_schedule(db, schedule_id)


@celery_app.task(name="finsight.agentic.scheduler_tick", autoretry_for=(), acks_late=True)
def scheduler_tick() -> dict:
    """Beat entry point. Does nothing unless the scheduler is enabled in settings AND autonomy is Level 2 or higher.
    It dispatches schedule jobs only; it has no order port and cannot create financial transactions."""
    if not get_settings().agentic_scheduler_enabled:
        return {"status": "disabled", "reason": "AGENTIC_SCHEDULER_ENABLED is false"}
    level = int(DbAutonomyStore(SessionLocal).level())
    if level < 2:
        return {"status": "idle", "reason": f"autonomy level is {level}; scheduled work needs level 2"}
    dispatched = []
    with SessionLocal() as db:
        ids = due_schedule_ids(db)
        from finsight.agentic import models as m
        for sid in ids:                                     # stamp first so a slow worker cannot cause a duplicate dispatch on the next tick
            row = db.get(m.AgenticSchedule, sid)
            if row is not None:
                row.last_run_at, row.last_status, row.last_message = datetime.now(UTC), "QUEUED", None
        db.commit()
    for sid in ids:
        run_schedule.delay(sid)
        dispatched.append(sid)
    return {"status": "ok", "dispatched": dispatched}

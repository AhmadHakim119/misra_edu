from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import logging
from typing import Callable

from sqlalchemy import func, select
from rq.exceptions import NoSuchJobError
from rq.job import Job
from sqlalchemy.orm import Session

from models import ProcessingJob
from services.audit_service import record_audit_event, safe_error_message
from services.job_queue_service import (
    ACTIVE_JOB_STATUSES,
    JOB_LEASE_SECONDS,
    activity_control_key,
    activity_status,
    dispatch_processing_job,
    finish_stopped_job,
    lock_grading_paper,
    redis_connection,
    stop_requested,
)


ACTIVE_RQ_STATUSES = {"queued", "started", "deferred", "scheduled"}
logger = logging.getLogger(__name__)


def orphan_after_seconds() -> int:
    try:
        return max(60, int(os.getenv("JOB_ORPHAN_AFTER_SECONDS", str(JOB_LEASE_SECONDS))))
    except ValueError:
        return JOB_LEASE_SECONDS


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def inspect_rq_job(job: ProcessingJob, connection) -> dict:
    if not job.rq_job_id:
        return {"status": "missing", "last_heartbeat": None}
    try:
        rq_job = Job.fetch(job.rq_job_id, connection=connection)
    except NoSuchJobError:
        return {"status": "missing", "last_heartbeat": None}
    status = rq_job.get_status(refresh=True)
    normalized = getattr(status, "value", str(status)).lower()
    return {
        "status": normalized,
        "last_heartbeat": _naive_utc(getattr(rq_job, "last_heartbeat", None)),
    }


def _candidate_pages(query):
    """Page by stable job ID so healthy entries cannot hide later orphans."""
    after = None
    while True:
        page_query = query if after is None else query.filter(ProcessingJob.id > after)
        page = page_query.order_by(ProcessingJob.id).limit(100).all()
        if not page:
            return
        after = page[-1].id
        yield from page


def recover_orphaned_jobs(
    db: Session,
    *,
    institution_id: str | None = None,
    stale_after_seconds: int | None = None,
    now: datetime | None = None,
    inspector: Callable[[ProcessingJob, object], dict] | None = None,
) -> dict:
    """Reconcile stale MariaDB job rows with Redis and safely requeue orphans."""
    current_time = now or db.scalar(select(func.now()))
    stale_seconds = stale_after_seconds or orphan_after_seconds()
    cutoff = current_time - timedelta(seconds=stale_seconds)
    rq_cutoff = (current_time if now else datetime.now(timezone.utc).replace(tzinfo=None)) - timedelta(seconds=stale_seconds)
    summary = {
        "queue_available": True,
        "checked": 0,
        "healthy": 0,
        "requeued": 0,
        "reconciled_completed": 0,
        "failed_at_limit": 0,
        "dispatch_failed": 0,
        "controls_settled": 0,
        "manual_review": 0,
        "job_ids": [],
    }

    try:
        connection = redis_connection()
        if inspector is None:
            connection.ping()
    except Exception as error:
        summary["queue_available"] = False
        summary["error"] = safe_error_message(error)
        return summary

    inspect = inspector or inspect_rq_job
    last_update = func.coalesce(ProcessingJob.updated_at, ProcessingJob.created_at)
    query = db.query(ProcessingJob).filter(ProcessingJob.status.in_(ACTIVE_JOB_STATUSES), last_update < cutoff)
    if institution_id:
        query = query.filter(ProcessingJob.institution_id == institution_id)
    for candidate in _candidate_pages(query):
        summary["checked"] += 1
        try:
            snapshot = inspect(candidate, connection)
        except Exception as error:
            summary["queue_available"] = False
            summary["error"] = safe_error_message(error)
            break
        rq_status = str(snapshot.get("status") or "missing").lower()
        heartbeat = _naive_utc(snapshot.get("last_heartbeat"))
        heartbeat_is_recent = bool(heartbeat and heartbeat >= rq_cutoff)
        dispatch_id = candidate.rq_job_id

        if ((rq_status == 'started' and heartbeat_is_recent) or
                (candidate.status != 'processing' and rq_status in ACTIVE_RQ_STATUSES - {'started'})):
            summary["healthy"] += 1
            continue
        lock_grading_paper(db, candidate.job_type, candidate.submission_id, candidate.institution_id)
        job = (
            db.query(ProcessingJob)
            .filter(
                ProcessingJob.id == candidate.id,
                ProcessingJob.status.in_(ACTIVE_JOB_STATUSES),
                last_update < cutoff,
                ProcessingJob.rq_job_id == dispatch_id,
            )
            .populate_existing().with_for_update()
            .first()
        )
        if not job:
            db.rollback()
            continue
        old_status = activity_status(job)
        if stop_requested(job):
            finish_stopped_job(job, db)
            job.rq_job_id = None
            db.commit()
            try:
                connection.delete(activity_control_key(job.id))
            except Exception:
                logger.warning('Could not clear the obsolete control key for job %s.', job.id)
            summary['controls_settled'] += 1
            summary['job_ids'].append(job.id)
            logger.warning('Recovered job %s: %s -> %s', job.id, old_status, activity_status(job))
            continue

        # A canceled or superseded worker can exit normally without saving marks.
        # Only the grading worker can attest that its results were committed.
        payload = job.payload or {}
        replay_safe = (not job.attempt_count or
                       (job.job_type == 'grade_submission' and not payload.get('operation')))
        if not replay_safe or not payload.get('_inference_profile'):
            job.status = 'failed'
            job.rq_job_id = None
            job.progress_message = 'Interrupted; saved work needs review'
            job.error_message = ('Worker ownership expired. Open the saved work before continuing.'
                                 if payload.get('_inference_profile') else
                                 'No saved AI setup. Select a setup and explicitly continue from the paper.')
            job.completed_at = current_time
            db.commit()
            summary['manual_review'] += 1
            summary['job_ids'].append(job.id)
            logger.warning('Recovered job %s: %s -> %s', job.id, old_status, job.status)
            continue

        if int(job.attempt_count or 0) >= int(job.max_attempts or 1):
            job.status = "failed"
            job.progress_message = "Orphaned job reached its retry limit"
            job.error_message = "Worker stopped before the job completed; retry limit reached."
            job.completed_at = current_time
            record_audit_event(
                db,
                institution_id=job.institution_id,
                actor_id=None,
                action="job_orphan_failed",
                entity_type="processing_job",
                entity_id=job.id,
                outcome="failure",
                details={"job_type": job.job_type, "attempt_count": job.attempt_count},
            )
            db.commit()
            summary["failed_at_limit"] += 1
            summary["job_ids"].append(job.id)
            logger.warning('Recovered job %s: %s -> %s', job.id, old_status, job.status)
            continue

        job.status = "retrying"
        job.rq_job_id = None
        job.progress_message = "Recovered abandoned work; retry queued"
        job.error_message = None
        job.completed_at = None
        db.commit()
        dispatched = dispatch_processing_job(job, db)
        dispatch_succeeded = dispatched.status == "queued"
        record_audit_event(
            db,
            institution_id=job.institution_id,
            actor_id=None,
            action="job_orphan_requeued" if dispatch_succeeded else "job_orphan_requeue_failed",
            entity_type="processing_job",
            entity_id=job.id,
            outcome="success" if dispatch_succeeded else "failure",
            details={"job_type": job.job_type, "attempt_count": job.attempt_count},
        )
        db.commit()
        if dispatch_succeeded:
            summary["requeued"] += 1
        else:
            summary["dispatch_failed"] += 1
        summary["job_ids"].append(job.id)
        logger.warning('Recovered job %s: %s -> %s', job.id, old_status, dispatched.status)

    return summary

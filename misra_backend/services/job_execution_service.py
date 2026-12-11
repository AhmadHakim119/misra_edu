from __future__ import annotations

from datetime import datetime
import logging
from threading import Event, Thread

from rq import get_current_job
from sqlalchemy.orm import Session
from sqlalchemy import func, update

from database import SessionLocal
from models import Answer, GradingRun, ProcessingJob, Question, Submission
from services.grading_service import process_grading, process_grading_with_policy
from services.ocr_service import process_batch, process_submission
from services.template_review_service import TemplateReviewRequired
from services.scan_intake_service import ScanOwnershipRequired
from services.audit_service import safe_error_message
from services.grading_scope_service import is_external_question, is_paper_question
from services.grading_errors import GradingResponseValidationError
from services.grading_control import GradingStopped, STAGE_PROGRESS, check_grading_active, grading_checkpoint, grading_stage
from services.inference_service import LocalInferenceCapacityError, LocalInferenceError, LocalInferenceInputError
from services.free_model_gateway import RoutedInferenceError
from services.job_queue_service import (JOB_HEARTBEAT_SECONDS, dispatch_processing_job,
                                        finish_stopped_job, lock_grading_paper, lock_job, stop_requested)

PROFILE_SUPPORT_VERSION = 4
logger = logging.getLogger(__name__)


class UnsavedInferenceProfile(ValueError):
    """Fail closed before reading student work on a legacy or invalid dispatch."""


def _heartbeat(stop, job_id, dispatch_id):
    while not stop.wait(JOB_HEARTBEAT_SECONDS):
        try:
            with SessionLocal() as db:
                touched = db.execute(update(ProcessingJob).where(
                    ProcessingJob.id == job_id,
                    ProcessingJob.rq_job_id == dispatch_id,
                    ProcessingJob.status == 'processing',
                ).values(updated_at=func.now()))
                db.commit()
                if not touched.rowcount:
                    return
        except Exception:
            logger.warning('Could not update worker heartbeat for job %s.', job_id)


def _recover_while_busy(stop):
    """Run maintenance independently so a slow sweep cannot delay lease renewal."""
    from services.job_recovery_service import recover_orphaned_jobs

    while not stop.wait(45):
        try:
            with SessionLocal() as db:
                recover_orphaned_jobs(db)
        except Exception:
            logger.warning('Busy worker could not complete job recovery.', exc_info=True)


def _progress_callback(job: ProcessingJob, db: Session):
    def update(current: int, total: int, message: str) -> None:
        check_grading_active(lock=True)
        job.progress_current = max(0, current)
        job.progress_total = max(0, total)
        job.progress_message = message[:255]
        db.commit()

    return update


def _grade_submission(job: ProcessingJob, db: Session) -> None:
    submission = db.query(Submission).filter(Submission.id == job.submission_id).first()
    if not submission:
        raise ValueError(f"Submission {job.submission_id} not found")

    answers = (
        db.query(Answer)
        .join(Question, Question.id == Answer.question_id)
        .filter(Answer.submission_id == submission.id)
        .order_by(Question.order_index.asc())
        .all()
    )
    if not answers:
        raise ValueError("This submission has no mapped answers to grade")

    scoped_questions = {q.id: q for q in db.query(Question).filter(Question.exam_id == submission.exam_id).all()}
    answers = [a for a in answers if is_paper_question(scoped_questions[a.question_id])]
    if not answers:
        raise ValueError("No paper-assessed answers are available to grade.")

    payload = dict(job.payload or {})
    mode = payload.get("mode", "auto")
    is_continuation = bool(payload.get('continued_from_job_id') or payload.get('continued_with_current_profile'))
    completed_answer_ids = set(payload.get("completed_answer_ids") or [])
    manual_marking_answer_ids = set(payload.get('manual_marking_answer_ids') or []) & {answer.id for answer in answers}
    saved_runs = db.query(GradingRun).filter_by(processing_job_id=job.id).all()
    saved_answer_ids = {run.answer_id for run in saved_runs}
    comparison_runs = saved_runs
    inherited_primary_ids = ({(answer.grading_raw_response or {}).get('grading_run_id') for answer in answers} - {None}
                             if is_continuation else set())
    if inherited_primary_ids:
        answer_ids = [answer.id for answer in answers]
        inherited_primaries = db.query(GradingRun).filter(GradingRun.id.in_(inherited_primary_ids),
                                                        GradingRun.answer_id.in_(answer_ids)).all()
        inherited_job_ids = {run.processing_job_id for run in inherited_primaries} - {None, job.id}
        comparison_runs = saved_runs + db.query(GradingRun).filter(GradingRun.processing_job_id.in_(inherited_job_ids),
            GradingRun.answer_id.in_(answer_ids)).all()
    comparison_pairs = {'text_only': set(), 'image_text': set()}
    for run in comparison_runs:
        package = (run.response_json or {}).get('grading_package') or {}
        routing = package.get('routing') or {}
        pair_id = routing.get('comparison_pair_id')
        if pair_id and run.mode in comparison_pairs and (
            run.processing_job_id == job.id or run.mode == 'image_text' or run.id in inherited_primary_ids
        ):
            comparison_pairs[run.mode].add((run.answer_id, pair_id))
    incomplete_comparisons = len(comparison_pairs['text_only'] - comparison_pairs['image_text'])
    lock_grading_paper(db, job.job_type, job.submission_id, job.institution_id)
    check_grading_active(lock=True)
    submission.status = "grading"
    submission.error_message = None
    job.progress_total = len(answers)
    db.commit()

    for index, answer in enumerate(answers):
        check_grading_active(lock=True)
        # A primary proposal can commit before its optional image comparison or
        # progress checkpoint. Keep that recorded run and any instructor review.
        if is_continuation:
            db.refresh(answer, attribute_names=['score', 'teacher_override_score'])
        recorded = answer.score is not None or answer.teacher_override_score is not None
        saved = answer.id in saved_answer_ids or (recorded and (is_continuation or answer.id in completed_answer_ids))
        capacity_exhausted = False
        if not saved and answer.id not in manual_marking_answer_ids:
            job.payload = {**(job.payload or {}), 'grading_stage': 'preparing', 'grading_stage_progress': STAGE_PROGRESS['preparing']}
            job.progress_message = f"Assessment and verification agents: answer {index + 1} of {len(answers)}"
            db.commit()
            try:
                if mode == "auto":
                    process_grading_with_policy(answer.id, db, processing_job_id=job.id)
                else:
                    process_grading(answer.id, db, mode=mode, processing_job_id=job.id)
            except LocalInferenceCapacityError:
                capacity_exhausted = True
            check_grading_active(lock=True)
        db.refresh(answer, attribute_names=['score', 'teacher_override_score'])
        marked = answer.score is not None or answer.teacher_override_score is not None
        if marked:
            completed_answer_ids.add(answer.id)
            manual_marking_answer_ids.discard(answer.id)
            if capacity_exhausted and db.query(GradingRun.id).filter_by(
                answer_id=answer.id, processing_job_id=job.id, mode='text_only'
            ).first():
                # This job saved the operational mark before its image comparison.
                incomplete_comparisons += 1
        elif capacity_exhausted or answer.id in manual_marking_answer_ids:
            manual_marking_answer_ids.add(answer.id)
        else:
            raise GradingResponseValidationError('missing_saved_grade', 'An expected grade is missing from the saved results. Review the paper and retry.')
        payload = dict(job.payload or {})
        payload["completed_answer_ids"] = sorted(completed_answer_ids)
        payload['manual_marking_answer_ids'] = sorted(manual_marking_answer_ids)
        payload.pop('grading_stage', None)
        payload.pop('grading_stage_progress', None)
        job.payload = payload
        job.progress_current = index + 1
        prefix = 'Manual marking needed for' if not marked else 'Kept the saved grade for' if saved else 'Graded'
        job.progress_message = f"{prefix} answer {index + 1} of {len(answers)}"
        db.commit()

    lock_grading_paper(db, job.job_type, job.submission_id, job.institution_id)
    check_grading_active(lock=True)
    db.refresh(submission)
    if incomplete_comparisons:
        job.payload = {**(job.payload or {}), 'incomplete_comparison_count': incomplete_comparisons}
    graded_answers = db.query(Answer).filter(Answer.submission_id == submission.id).all()
    paper_grades = [answer for answer in graded_answers if is_paper_question(scoped_questions[answer.question_id])]
    submission.status = (
        "needs_review"
        if manual_marking_answer_ids or incomplete_comparisons or any(answer.needs_review for answer in paper_grades)
        else "graded"
    )
    db.commit()


def execute_processing_job(processing_job_id: str) -> None:
    """RQ entry point. The queue passes only the durable job UUID."""
    db = SessionLocal()
    job: ProcessingJob | None = None
    from services.inference_profiles import activate, capture_job_profile, reset
    from services.inference_profiles import TEXT_ONLY_IMAGE_ERROR
    profile_token = checkpoint_token = stage_token = None
    rq_job = get_current_job()
    dispatch_id = None
    claimed = False
    heartbeat_stop = Event()

    def current_attempt(current):
        return current and current.status == 'processing' and current.rq_job_id == dispatch_id

    def checkpoint(*, lock=False):
        if not rq_job and job.job_type!='grade_submission':
            if not current_attempt(job) or stop_requested(job):raise GradingStopped()
            return
        if lock:
            # Do not refresh the ORM instance: the current step may have
            # assigned progress payload fields that have not been saved yet.
            with db.no_autoflush:
                current = db.query(ProcessingJob.status, ProcessingJob.rq_job_id, ProcessingJob.payload).filter_by(
                    id=processing_job_id).with_for_update().first()
            if not current_attempt(current) or stop_requested(current):
                raise GradingStopped()
        else:
            with SessionLocal() as reader:
                current = reader.get(ProcessingJob, processing_job_id)
                if not current_attempt(current) or stop_requested(current):
                    raise GradingStopped()

    def report_stage(stage):
        with SessionLocal() as writer:
            current = lock_job(writer, processing_job_id)
            if not current_attempt(current) or stop_requested(current):
                raise GradingStopped()
            payload = dict(current.payload or {})
            progress = max(payload.get('grading_stage_progress', 0), STAGE_PROGRESS[stage])
            if payload.get('grading_stage') != stage:
                current.payload = {**payload, 'grading_stage': stage, 'grading_stage_progress': progress}
                writer.commit()

    try:
        job = lock_job(db, processing_job_id)
        if not job:
            raise ValueError(f"Processing job {processing_job_id} not found")
        if job.status not in {'queued', 'retrying'} or stop_requested(job) or (rq_job and job.rq_job_id != rq_job.id):
            return

        dispatch_id = job.rq_job_id
        claimed = True
        job.status = "processing"
        job.attempt_count = int(job.attempt_count or 0) + 1
        job.started_at = job.started_at or datetime.now()
        job.completed_at = None
        job.error_message = None
        job.progress_message = "Worker started"
        db.commit()

        snapshot = (job.payload or {}).get('_inference_profile')
        try:
            if snapshot is None and rq_job:
                raise ValueError('No AI setup is recorded for this job. Select a setup and explicitly continue from the paper.')
            snapshot = snapshot if snapshot is not None else capture_job_profile()
            profile_token = activate(snapshot)
        except (TypeError, ValueError) as error:
            raise UnsavedInferenceProfile(str(error)) from None
        logger.info('Job %s started with profile %s and providers %s', job.id, snapshot['id'],
                    ', '.join(f"{task}={config['provider']}/{config['model']}"
                              for task, config in snapshot['tasks'].items()))
        if rq_job:
            Thread(target=_heartbeat, args=(heartbeat_stop, job.id, dispatch_id), daemon=True).start()
            Thread(target=_recover_while_busy, args=(heartbeat_stop,), daemon=True).start()
        checkpoint_token = grading_checkpoint.set(checkpoint)
        if job.job_type == 'grade_submission':
            stage_token = grading_stage.set(report_stage)
        progress = _progress_callback(job, db)
        if job.job_type == "material_ingestion":
            from services.course_material_service import ingest_material_job
            ingest_material_job(job, db, progress)
        elif job.job_type == "exam_setup":
            from services.exam_setup_service import extract_setup_documents
            extract_setup_documents(job, db, progress)
        elif job.job_type == "ocr_submission":
            if (job.payload or {}).get('operation') == 'read_answer_area':
                from services.answer_area_service import read_area_job
                read_area_job(job,db,progress)
            elif (job.payload or {}).get('operation') == 'locate_answers':
                from services.answer_location_service import run_location_job
                run_location_job(job, db, progress)
            else:
                options = {"reprocess": True} if (job.payload or {}).get("reprocess") else {}
                if job.submission_id not in (job.payload or {}).get('extracted_submission_ids', []):
                    process_submission(job.submission_id, db, progress_callback=progress,
                                       processing_job_id=job.id, **options)
                from services.answer_location_service import automatic_locations
                automatic_locations(job, db, progress)
        elif job.job_type == "ocr_batch":
            payload = job.payload or {}
            process_batch(
                job.batch_id,
                db,
                progress_callback=progress,
                submission_ids=payload.get("submission_ids"),
                processing_job_id=job.id,
            )
            from services.answer_location_service import automatic_locations
            automatic_locations(job, db, progress)
        elif job.job_type == "grade_submission":
            if (job.payload or {}).get('operation') == 'regrade_corrected_answer':
                from services.answer_area_service import regrade_corrected_answer
                regrade_corrected_answer(job,db,progress)
            else:
                _grade_submission(job, db)
        else:
            raise ValueError(f"Unsupported processing job type: {job.job_type}")

        checkpoint(lock=True)
        job.status = "completed"
        job.progress_current = job.progress_total
        if (job.payload or {}).get('manual_marking_answer_ids'):
            job.progress_message = 'Some answers exceeded Ollama’s capacity. Open the paper and use Mark by question for the ungraded answers.'
        elif (job.payload or {}).get('incomplete_comparison_count'):
            job.progress_message = 'Saved primary grades. An image comparison is incomplete; review the saved proposals.'
        else:
            job.progress_message = 'Completed'
        job.completed_at = datetime.now()
        db.commit()
    except Exception as error:
        db.rollback()
        job = db.get(ProcessingJob, processing_job_id)
        if job and claimed:
            lock_grading_paper(db, job.job_type, job.submission_id, job.institution_id)
        job = lock_job(db, processing_job_id)
        if claimed and not current_attempt(job):
            return
        if job and claimed:
            if stop_requested(job):
                finish_stopped_job(job, db)
                db.commit()
                logger.info('Grading stopped for job %s. No further answers will be processed.', processing_job_id)
                return
            if (isinstance(error, GradingStopped) and dispatch_id
                    and (job.payload or {}).get('_pause_cancelled_dispatch') == dispatch_id):
                # A user can press "Keep running" while this worker is crossing a
                # checkpoint.  The Redis signal has then been removed, but this
                # attempt has already raised.  Continue from durable saved work on
                # one fresh RQ attempt; never create another ProcessingJob row.
                job.status = 'retrying'
                job.rq_job_id = None
                job.error_message = None
                job.completed_at = None
                job.progress_message = 'Pause cancelled; resuming saved work'
                db.commit()
                dispatch_processing_job(job, db)
                logger.info('Pause cancellation raced with checkpoint for job %s; requeued the same job.', processing_job_id)
                return
            safe_error = safe_error_message(error)
            validation_failed = isinstance(error, GradingResponseValidationError)
            local_failed = isinstance(error, (LocalInferenceError, LocalInferenceInputError)) or str(error).startswith(TEXT_ONLY_IMAGE_ERROR)
            routing_failed = isinstance(error, RoutedInferenceError)
            profile_failed = isinstance(error, UnsavedInferenceProfile)
            template_blocked = isinstance(error, TemplateReviewRequired)
            ownership_blocked = isinstance(error, ScanOwnershipRequired)
            exhausted = (validation_failed or local_failed or routing_failed or profile_failed or template_blocked
                         or ownership_blocked or isinstance(error, GradingStopped)
                         or int(job.attempt_count or 0) >= int(job.max_attempts or 1))
            if exhausted and rq_job:
                rq_job.retries_left = 0
            job.status = "failed" if exhausted else "retrying"
            job.error_message = safe_error
            job.progress_message = (
                "AI response rejected; review or retry grading" if validation_failed
                else "Local AI needs attention" if local_failed
                else "OpenRouter needs attention" if routing_failed
                else "Saved AI setup needs attention" if profile_failed
                else "Template checks need instructor review" if template_blocked
                else "Page ownership must be verified" if ownership_blocked
                else "Retry limit reached" if exhausted else "Failed; waiting to retry"
            )
            job.completed_at = datetime.now() if exhausted else None
            if job.job_type == "material_ingestion":
                from models import MaterialVersion
                version = db.query(MaterialVersion).filter(
                    MaterialVersion.id == (job.payload or {}).get("material_version_id"),
                    MaterialVersion.processing_job_id == job.id,
                    MaterialVersion.status == "draft",
                ).first()
                if version:
                    version.ingestion_status = "failed" if exhausted else "retrying"
                    version.error_message = safe_error
            if exhausted and job.job_type == "grade_submission" and job.submission_id:
                submission = (
                    db.query(Submission)
                    .filter(Submission.id == job.submission_id)
                    .first()
                )
                if submission and submission.status == "grading":
                    submission.status = "extracted"
                    submission.error_message = safe_error
            db.commit()
        raise
    finally:
        heartbeat_stop.set()
        if stage_token is not None:
            grading_stage.reset(stage_token)
        if checkpoint_token is not None:
            grading_checkpoint.reset(checkpoint_token)
        if profile_token is not None:
            reset(profile_token)
        db.close()

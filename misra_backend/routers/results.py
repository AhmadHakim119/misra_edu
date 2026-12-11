import io
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response, Query
from PIL import Image
from pdf2image import convert_from_bytes
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from models import (
    Answer,
    AnswerSource,
    Batch,
    Course,
    Exam,
    GradingRun,
    ProcessingJob,
    Question,
    ReviewLabel,
    Student,
    Submission,
    User,
)
from schemas.page_recovery_input import (
    PageRecoveryConfirmRequest,
    PageRecoveryPreviewRequest,
)
from schemas.source_mapping_input import SourceMappingRequest, UnmatchedSegmentResolutionRequest
from schemas.source_mapping_input import BulkSegmentResolutionRequest
from schemas.source_mapping_input import SourceTextCorrectionRequest, SourceExclusionRequest
from schemas.public_results import ResultRecord, AnswerRecord
from schemas.submission_metadata_input import SubmissionMetadataUpdate
from services.extraction_review_service import (
    bulk_resolve_segments,
    build_extraction_review,
    move_answer_source,
    remove_manually_assigned_source,
    resolve_unmatched_segment,
)
from services.page_recovery_service import (
    confirm_page_recovery,
    preview_page_recovery,
)
from services.auth_dependencies import require_instructor
from services.audit_service import record_audit_event
from services.job_queue_service import create_processing_job, job_to_dict
from services.ocr_service import assert_reprocessing_allowed
from services.template_review_service import TemplateDecision, save_template_decision

router = APIRouter(prefix="/api", tags=["results"])


@router.get('/exams/{exam_id}/learning-insights')
def assessment_learning_insights(exam_id: str, db: Session = Depends(get_db),
                                 user: User = Depends(require_instructor)):
    exam = db.query(Exam).filter(Exam.id == exam_id, Exam.institution_id == user.institution_id).first()
    if not exam:
        raise HTTPException(404, 'Assessment not found')
    from services.learning_insights_service import learning_insights
    return learning_insights(db, exam)


def _owned_submission(submission_id: str, db: Session, user: User) -> Submission | None:
    return db.query(Submission).filter(
        Submission.id == submission_id,
        Submission.institution_id == user.institution_id,
    ).first()


def _owned_source(source_id: str, db: Session, user: User) -> AnswerSource | None:
    return (
        db.query(AnswerSource)
        .join(Answer, Answer.id == AnswerSource.answer_id)
        .join(Submission, Submission.id == Answer.submission_id)
        .filter(
            AnswerSource.id == source_id,
            Submission.institution_id == user.institution_id,
        )
        .first()
    )


@router.post("/submissions/{submission_id}/reprocess-extraction", status_code=202)
def reprocess_extraction(
    submission_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    submission = _owned_submission(submission_id, db, user)
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found")
    active_grading = db.query(ProcessingJob).filter(
        ProcessingJob.submission_id == submission.id,
        ProcessingJob.institution_id == user.institution_id,
        ProcessingJob.job_type == "grade_submission",
        ProcessingJob.status.in_(("queued", "processing", "retrying")),
    ).first()
    if active_grading:
        raise HTTPException(status_code=409, detail="Wait for the active grading job to finish first")
    try:
        assert_reprocessing_allowed(submission, db)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if not _stored_submission_path(submission.original_file_path).is_file():
        raise HTTPException(status_code=404, detail="Original paper is no longer available")
    job, created = create_processing_job(
        db, institution_id=user.institution_id, requested_by=user.id,
        job_type="ocr_submission", submission_id=submission.id,
        progress_total=submission.page_count, payload={"reprocess": True},
    )
    if created:
        record_audit_event(
            db, institution_id=user.institution_id, actor_id=user.id,
            action="extraction_reprocess_requested", entity_type="submission",
            entity_id=submission.id, details={"job_id": job.id},
        )
        db.commit()
    return {"job": job_to_dict(job), "created": created}

@router.get("/results/{submission_id}", response_model=ResultRecord)
async def get_results(
    submission_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    submission = _owned_submission(submission_id, db, user)
    if not submission:
        raise HTTPException(status_code=404, detail=f"Submission {submission_id} not found")

    answers = db.query(Answer).filter(Answer.submission_id == submission_id).all()
    from models import Question
    from services.grading_scope_service import scope_summary
    grading_scope = scope_summary(db.query(Question).filter(Question.exam_id == submission.exam_id).all())
    removed_answers = [a for a in answers if a.question_id in grading_scope['removed_question_ids']]
    answers = [a for a in answers if a.question_id not in grading_scope['removed_question_ids']]
    external_answers = [a for a in answers if a.question_id in grading_scope["external_question_ids"]]
    answers = [a for a in answers if a.question_id not in grading_scope["external_question_ids"]]
    latest_review_labels = []
    from services.review_state_service import latest_operational_label
    for answer in answers:
        label = latest_operational_label(db, answer)
        if label:
            latest_review_labels.append(label)

    return {
        "submission": submission,
        "answers": answers,
        "latest_review_labels": latest_review_labels,
        "grading_scope": grading_scope,
        "external_answers": external_answers,
        "removed_answers": removed_answers,
    }


@router.get("/submissions")
def list_submissions(
    exam_id: str = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    query = db.query(Submission).filter(Submission.institution_id == user.institution_id)
    if exam_id:
        query = query.filter(Submission.exam_id == exam_id)

    submissions = query.order_by(Submission.uploaded_at.desc()).all()
    latest_ocr_jobs = {}
    latest_grading_jobs = {}
    submission_ids = [submission.id for submission in submissions]
    if submission_ids:
        jobs = (
            db.query(ProcessingJob)
            .filter(
                ProcessingJob.submission_id.in_(submission_ids),
                ProcessingJob.institution_id == user.institution_id,
                ProcessingJob.job_type.in_(("ocr_submission", "grade_submission")),
            )
            .order_by(ProcessingJob.created_at.desc(), ProcessingJob.id.desc())
            .all()
        )
        for job in jobs:
            if (job.payload or {}).get('operation') in {'locate_answers','read_answer_area'}:
                continue
            target = latest_ocr_jobs if job.job_type == "ocr_submission" else latest_grading_jobs
            previous = target.setdefault(job.submission_id, job)
            if (job.job_type == 'grade_submission' and job.status in ('queued', 'processing', 'retrying')
                    and previous.status not in ('queued', 'processing', 'retrying')):
                target[job.submission_id] = job

    items = []
    for submission in submissions:
        report = build_extraction_review(submission.id, db)
        # Reuse the paper-only question rows; do not count externally assessed work.
        scores = [row["answer"].get("teacher_override_score") if row["answer"].get("teacher_override_score") is not None
            else row["answer"].get("score") for row in report["questions"] if row.get("answer")]
        recorded = [score for score in scores if score is not None]
        grading_summary = {"recorded_score": sum(recorded) if recorded else None,
            "max_score": sum(row["question"]["max_score"] or 0 for row in report["questions"]),
            "graded_count": len(recorded), "expected_count": len(report["questions"]),
            "complete": bool(report["questions"]) and len(recorded) == len(report["questions"]),
            "review_count": sum(bool(row["answer"].get("needs_review") or row["answer"].get("review_status") == "pending")
                for row in report["questions"] if row.get("answer")),
            "scope_kind": report["grading_scope"]["kind"]}
        latest_job = latest_ocr_jobs.get(submission.id)
        grading_job = latest_grading_jobs.get(submission.id)
        items.append(
            {
                **report["submission"],
                "readiness": report["readiness"],
                "grading_summary": grading_summary,
                "latest_ocr_job": job_to_dict(latest_job) if latest_job else None,
                "latest_grading_job": job_to_dict(grading_job) if grading_job else None,
            }
        )
    return items


@router.get("/submissions/{submission_id}/extraction-review")
def get_extraction_review(
    submission_id: str,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    response.headers["Cache-Control"] = "no-store, max-age=0"
    if not _owned_submission(submission_id, db, user):
        raise HTTPException(status_code=404, detail="Submission not found")
    try:
        return build_extraction_review(submission_id, db)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.put("/submissions/{submission_id}/template-review")
def update_template_review(
    submission_id: str, payload: TemplateDecision, response: Response,
    db: Session = Depends(get_db), user: User = Depends(require_instructor),
):
    response.headers["Cache-Control"] = "no-store, max-age=0"
    submission = _owned_submission(submission_id, db, user)
    if not submission:
        raise HTTPException(404, "Submission not found")
    try:
        return save_template_decision(db, submission, user.id, payload)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.delete("/submissions/{submission_id}")
def delete_submission(
    submission_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    submission = _owned_submission(submission_id, db, user)
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found")

    active_job = db.query(ProcessingJob.id).filter(
        ProcessingJob.submission_id == submission.id,
        ProcessingJob.status.in_(("queued", "processing", "retrying")),
    ).first()
    if active_job:
        raise HTTPException(
            status_code=409,
            detail="This paper is still being processed. Wait for the job to finish before deleting it.",
        )

    stored_path = _stored_submission_path(submission.original_file_path)
    batch_id = submission.batch_id
    answer_ids = [
        answer_id
        for (answer_id,) in db.query(Answer.id).filter(
            Answer.submission_id == submission.id
        ).all()
    ]

    try:
        if answer_ids:
            db.query(ReviewLabel).filter(
                ReviewLabel.answer_id.in_(answer_ids)
            ).delete(synchronize_session=False)
            db.query(AnswerSource).filter(
                AnswerSource.answer_id.in_(answer_ids)
            ).delete(synchronize_session=False)
            db.query(GradingRun).filter(
                GradingRun.answer_id.in_(answer_ids)
            ).delete(synchronize_session=False)
            db.query(Answer).filter(
                Answer.id.in_(answer_ids)
            ).delete(synchronize_session=False)

        db.query(ProcessingJob).filter(
            ProcessingJob.submission_id == submission.id
        ).delete(synchronize_session=False)
        db.delete(submission)
        db.flush()

        record_audit_event(
            db,
            institution_id=user.institution_id,
            actor_id=user.id,
            action="submission_deleted",
            entity_type="submission",
            entity_id=submission_id,
            details={
                "exam_id": submission.exam_id,
                "page_count": submission.page_count,
                "answer_count": len(answer_ids),
            },
        )

        if batch_id:
            batch = db.query(Batch).filter(Batch.id == batch_id).first()
            if batch:
                remaining = db.query(Submission).filter(Submission.batch_id == batch.id).all()
                batch.total_count = len(remaining)
                batch.completed_count = sum(
                    item.status in {"extracted", "graded", "needs_review", "reviewed"}
                    for item in remaining
                )
                batch.failed_count = sum(item.status == "error" for item in remaining)

        db.commit()
    except Exception:
        db.rollback()
        raise

    file_removed = False
    try:
        stored_path.unlink(missing_ok=True)
        if stored_path.suffix.lower() == '.pdf' and re.fullmatch(r'[a-f0-9]{32}', stored_path.stem):
            stored_path.with_suffix('.docx').unlink(missing_ok=True)
        file_removed = not stored_path.exists()
    except OSError:
        file_removed = False

    return {
        "deleted": True,
        "submission_id": submission_id,
        "file_removed": file_removed,
    }


@router.patch("/submissions/{submission_id}/metadata")
def update_submission_metadata(
    submission_id: str,
    payload: SubmissionMetadataUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    submission = db.query(Submission).filter(
        Submission.id == submission_id,
        Submission.institution_id == user.institution_id,
    ).first()
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found")

    student_name = payload.student_name.strip() if payload.student_name else None
    student_number = payload.student_number.strip() if payload.student_number else None
    instructor_name = payload.instructor_name.strip() if payload.instructor_name else None
    if student_name and student_number:
        student = db.query(Student).filter(
            Student.institution_id == submission.institution_id,
            Student.student_number == student_number,
        ).first()
        if not student:
            student = Student(
                id=str(uuid.uuid4()),
                institution_id=submission.institution_id,
                student_number=student_number,
                full_name=student_name,
            )
            db.add(student)
        else:
            student.full_name = student_name
        submission.student_id = student.id
        submission.extracted_student_name = student.full_name
        submission.extracted_student_number = student.student_number
        submission.identity_status = "matched"
    else:
        submission.student_id = None
        submission.extracted_student_name = student_name or None
        submission.extracted_student_number = student_number or None
    if not student_name and not student_number:
        submission.identity_status = "unmatched_blank"
    elif not (student_name and student_number):
        submission.identity_status = "unmatched_extracted"

    exam = db.query(Exam).filter(Exam.id == submission.exam_id).first()
    course = db.query(Course).filter(Course.id == exam.course_id).first() if exam else None
    if course and 'instructor_name' in payload.model_fields_set:
        course.instructor_name = instructor_name or None

    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="That student number already belongs to another student record. Check the name and number, then try again.",
        ) from error
    return build_extraction_review(submission.id, db)


@router.put("/submissions/{submission_id}/unmatched-segments/{unmatched_index}")
def update_unmatched_segment(
    submission_id: str,
    unmatched_index: int,
    payload: UnmatchedSegmentResolutionRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    submission = _owned_submission(submission_id, db, user)
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found")
    if payload.question_id:
        question = db.query(Question).filter(
            Question.id == payload.question_id,
            Question.exam_id == submission.exam_id,
            Question.institution_id == user.institution_id,
        ).first()
        if not question:
            raise HTTPException(status_code=404, detail="Question not found")
    try:
        return resolve_unmatched_segment(
            submission_id=submission_id,
            unmatched_index=unmatched_index,
            action=payload.action,
            question_id=payload.question_id,
            page_index=payload.page_index,
            db=db,
        )
    except ValueError as error:
        status_code = 404 if "not found" in str(error).lower() else 409
        raise HTTPException(status_code=status_code, detail=str(error)) from error


@router.put("/submissions/{submission_id}/segments/bulk-resolve")
def bulk_resolve_submission_segments(
    submission_id: str,
    payload: BulkSegmentResolutionRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    if not _owned_submission(submission_id, db, user):
        raise HTTPException(status_code=404, detail="Submission not found")
    if payload.question_id:
        question = db.query(Question).filter(
            Question.id == payload.question_id,
            Question.institution_id == user.institution_id,
        ).first()
        if not question:
            raise HTTPException(status_code=404, detail="Question not found")
    try:
        return bulk_resolve_segments(
            submission_id=submission_id,
            action=payload.action,
            question_id=payload.question_id,
            source_ids=payload.source_ids,
            unmatched_indices=payload.unmatched_indices,
            db=db,
        )
    except ValueError as error:
        message = str(error)
        status_code = 404 if "not found" in message.lower() else 409
        raise HTTPException(status_code=status_code, detail=message) from error


def _stored_submission_path(raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    backend_root = Path(__file__).resolve().parent.parent
    candidates = [Path.cwd() / path, backend_root / path]
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return candidates[-1].resolve()


@router.get("/submissions/{submission_id}/source-locations")
def get_source_locations(
    submission_id: str,
    response: Response,
    page_index: int = Query(ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    submission = _owned_submission(submission_id, db, user)
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found")
    if page_index >= submission.page_count:
        raise HTTPException(status_code=404, detail="Page not found")
    sources = (db.query(AnswerSource).join(Answer, Answer.id == AnswerSource.answer_id)
               .filter(Answer.submission_id == submission.id, Answer.institution_id == user.institution_id,
                       AnswerSource.page_index == page_index)
               .order_by(AnswerSource.segment_index).all())
    response.headers["Cache-Control"] = "no-store, max-age=0"
    from services.source_location_service import page_source_locations
    result = page_source_locations(_stored_submission_path(submission.original_file_path), page_index, sources)
    from services.answer_location_service import saved_locations
    # A unique complete native-text match remains stronger than a vision estimate.
    for source_id, location in saved_locations(db, submission, page_index, sources).items():
        if result['sources'].get(source_id, {}).get('status') != 'located':
            result['sources'][source_id] = location
    from services.answer_area_service import latest_revision
    for source in sources:
        revision=latest_revision(db,source,user.institution_id)
        if revision:
            result['sources'][source.id]={'status':'located','method':'instructor_confirmed_area',
                'bounding_box':revision['bounding_box'],'revision_id':revision['id']}
    coarse = [key for key, value in result['sources'].items()
              if value.get('method') == 'vision_grid' and value.get('status') == 'located']
    if coarse:
        from services.source_location_service import refine_scan_location
        from services.answer_location_service import page_image
        try:
            image = page_image(_stored_submission_path(submission.original_file_path), page_index)
            for source_id in coarse:
                result['sources'][source_id] = refine_scan_location(image, result['sources'][source_id])
        except Exception:
            # Display refinement never fails the paper, starts inference or alters
            # saved coordinates. Unchecked coarse geometry must stay explicit.
            for source_id in coarse:
                location = dict(result['sources'][source_id])
                location['reported_bounding_box'] = location.pop('bounding_box', None)
                location.update(status='unverified', reason='display_geometry_unavailable', geometry_check='ink_support_unavailable')
                result['sources'][source_id] = location
    return result


@router.post('/submissions/{submission_id}/locate-answers', status_code=202)
def locate_submission_answers(
    submission_id: str,
    page_index: int = Query(ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
    automatic: bool = False,
):
    from services.answer_location_service import OPERATION, MAX_SOURCES, fingerprint, sources_for_page, previous_location_attempt
    from services.job_queue_service import ACTIVE_JOB_STATUSES, create_processing_job, job_to_dict
    submission = _owned_submission(submission_id, db, user)
    if not submission:
        raise HTTPException(status_code=404, detail='Submission not found')
    if page_index >= submission.page_count:
        raise HTTPException(status_code=404, detail='Page not found')
    # Serialize requests for this paper and share the existing durable OCR queue.
    db.query(Submission).filter(Submission.id == submission.id).with_for_update().one()
    sources = sources_for_page(db, submission, page_index)
    if not 1 <= len(sources) <= MAX_SOURCES:
        raise HTTPException(status_code=409, detail='This page needs between 1 and 50 extracted parts to locate.')
    if automatic:
        previous, record = previous_location_attempt(db, submission, page_index, sources)
        if previous:
            # The page may have been localized within a larger extraction/batch job.
            result = job_to_dict(previous)
            if (previous.payload or {}).get('operation') != OPERATION:
                result.update(operation=OPERATION, submission_id=submission.id, page_index=page_index,
                              status='completed')
            return {'job': result, 'reused': True}
    from sqlalchemy import or_
    scope = ProcessingJob.submission_id == submission.id
    if submission.batch_id:
        scope = or_(scope, ProcessingJob.batch_id == submission.batch_id)
    running = db.query(ProcessingJob).filter(scope,
        ProcessingJob.institution_id == user.institution_id,
        ProcessingJob.status.in_(ACTIVE_JOB_STATUSES)).first()
    if running:
        if (running.job_type == 'ocr_submission' and (running.payload or {}).get('operation') == OPERATION
                and (running.payload or {}).get('page_index') == page_index):
            return {'job': job_to_dict(running)}
        if automatic:
            return {'waiting_for': job_to_dict(running)}
        raise HTTPException(status_code=409, detail='Wait for the current paper task to finish before locating answers.')
    job, _ = create_processing_job(db, institution_id=user.institution_id, requested_by=user.id,
        job_type='ocr_submission', submission_id=submission.id, progress_total=1,
        payload={'operation': OPERATION, 'page_index': page_index, 'source_fingerprint': fingerprint(sources)})
    record_audit_event(db, institution_id=user.institution_id, actor_id=user.id,
        action='answer_location_requested', entity_type='processing_job', entity_id=job.id,
        details={'page_index': page_index, 'display_only': True})
    db.commit()
    return {'job': job_to_dict(job)}


@router.get("/submissions/{submission_id}/pages/{page_index}")
def get_submission_page(
    submission_id: str,
    page_index: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    submission = _owned_submission(submission_id, db, user)
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found")
    if page_index < 0 or page_index >= submission.page_count:
        raise HTTPException(status_code=404, detail="Page not found")

    path = _stored_submission_path(submission.original_file_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Stored submission file not found")
    file_bytes = path.read_bytes()
    if path.suffix.lower() == ".pdf":
        pages = convert_from_bytes(
            file_bytes,
            first_page=page_index + 1,
            last_page=page_index + 1,
        )
        if not pages:
            raise HTTPException(status_code=404, detail="Page not found")
        buffer = io.BytesIO()
        pages[0].save(buffer, format="JPEG", quality=86, optimize=True)
        return Response(content=buffer.getvalue(), media_type="image/jpeg")

    image = Image.open(io.BytesIO(file_bytes))
    media_type = Image.MIME.get(image.format, "application/octet-stream")
    return Response(content=file_bytes, media_type=media_type)


@router.put("/answer-sources/{source_id}/question")
def update_answer_source_question(
    source_id: str,
    payload: SourceMappingRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    source = _owned_source(source_id, db, user)
    if not source:
        raise HTTPException(status_code=404, detail="Answer source not found")
    answer = db.query(Answer).filter(Answer.id == source.answer_id).first()
    submission = _owned_submission(answer.submission_id, db, user) if answer else None
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found")
    question = db.query(Question).filter(
        Question.id == payload.question_id,
        Question.institution_id == user.institution_id,
        Question.exam_id == submission.exam_id,
    ).first()
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")
    try:
        return move_answer_source(source_id, payload.question_id, db)
    except ValueError as error:
        status_code = 404 if "not found" in str(error).lower() else 409
        raise HTTPException(status_code=status_code, detail=str(error)) from error


@router.patch('/answer-sources/{source_id}/text')
def correct_source_text(source_id: str, payload: SourceTextCorrectionRequest,
                        db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    source = _owned_source(source_id, db, user)
    if not source:
        raise HTTPException(404, 'Answer source not found')
    answer = db.get(Answer, source.answer_id)
    from services.extraction_review_service import _assert_answer_is_ungraded, _rebuild_answer_from_sources
    try:
        _assert_answer_is_ungraded(answer, db)
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    if db.query(ProcessingJob).filter(ProcessingJob.submission_id == answer.submission_id,
        ProcessingJob.institution_id == user.institution_id,
        ProcessingJob.status.in_(['queued','processing','retrying'])).first():
        raise HTTPException(409, 'Wait for this paper’s active job before editing extraction.')
    if source.extracted_text != payload.expected_text:
        raise HTTPException(409, 'This transcription changed. Reload before saving your correction.')
    if not payload.text.strip():
        raise HTTPException(422, 'Enter the transcription visible on the paper.')
    segment = dict(source.ocr_segment or {})
    segment.setdefault('original_extracted_text', source.extracted_text)
    segment['instructor_corrected'] = True
    source.ocr_segment = segment
    source.extracted_text = payload.text
    db.flush(); _rebuild_answer_from_sources(answer, db)
    record_audit_event(db, institution_id=user.institution_id, actor_id=user.id,
        action='extraction_text_corrected', entity_type='answer_source', entity_id=source.id,
        details={'submission_id':answer.submission_id})
    db.commit()
    return build_extraction_review(answer.submission_id, db)


@router.post('/answer-sources/{source_id}/exclude')
def exclude_extracted_source(source_id: str, payload: SourceExclusionRequest,
    db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    source=_owned_source(source_id,db,user)
    if not source:
        raise HTTPException(404,'Answer source not found')
    if not payload.confirm_reviewed:
        raise HTTPException(422,'Confirm removal from this paper.')
    from services.extraction_review_service import _assert_answer_is_ungraded, source_removal_token
    from services.answer_area_service import latest_revision
    answer=db.query(Answer).filter_by(id=source.answer_id).with_for_update().populate_existing().one()
    source=db.query(AnswerSource).filter_by(id=source_id).with_for_update().populate_existing().one()
    try:
        _assert_answer_is_ungraded(answer,db)
        if source_removal_token(source,latest_revision(db,source,user.institution_id)) != payload.review_token:
            raise ValueError('This extracted entry changed. Refresh Extraction before removing it.')
        record_audit_event(db,institution_id=user.institution_id,actor_id=user.id,
            action='extracted_entry_excluded',entity_type='answer_source',entity_id=source.id,
            details={'submission_id':answer.submission_id,'question_id':answer.question_id})
        return bulk_resolve_segments(submission_id=answer.submission_id,action='ignore',question_id=None,
            source_ids=[source.id],unmatched_indices=[],db=db)
    except ValueError as error:
        db.rollback()
        raise HTTPException(409,str(error)) from None


@router.delete("/answer-sources/{source_id}")
def delete_manually_assigned_answer_source(
    source_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    if not _owned_source(source_id, db, user):
        raise HTTPException(status_code=404, detail="Answer source not found")
    try:
        return remove_manually_assigned_source(source_id, db)
    except ValueError as error:
        status_code = 404 if "not found" in str(error).lower() else 409
        raise HTTPException(status_code=status_code, detail=str(error)) from error


@router.post("/submissions/{submission_id}/pages/{page_index}/reextract")
def reextract_submission_page(
    submission_id: str,
    page_index: int,
    payload: PageRecoveryPreviewRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    if not _owned_submission(submission_id, db, user):
        raise HTTPException(status_code=404, detail="Submission not found")
    try:
        return preview_page_recovery(
            submission_id,
            page_index,
            payload.question_numbers,
            db,
            bounding_box=payload.bounding_box,
        )
    except ValueError as error:
        status_code = 404 if "not found" in str(error).lower() else 400
        raise HTTPException(status_code=status_code, detail=str(error)) from error
    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"Page recovery OCR failed: {error}",
        ) from error


@router.post("/submissions/{submission_id}/pages/{page_index}/confirm-reextract")
def confirm_submission_page_reextract(
    submission_id: str,
    page_index: int,
    payload: PageRecoveryConfirmRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    if not _owned_submission(submission_id, db, user):
        raise HTTPException(status_code=404, detail="Submission not found")
    try:
        return confirm_page_recovery(
            submission_id,
            page_index,
            payload.question_numbers,
            payload.segments,
            payload.preview_signature,
            db,
            capacity_page_reviewed=payload.capacity_page_reviewed,
        )
    except ValueError as error:
        status_code = 404 if "not found" in str(error).lower() else 409
        raise HTTPException(status_code=status_code, detail=str(error)) from error

@router.get("/review-queue", response_model=list[AnswerRecord])
async def get_review_queue(
    exam_id: str = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    query = (
        db.query(Answer)
        .join(Submission, Submission.id == Answer.submission_id)
        .filter(
            Answer.needs_review.is_(True),
            Submission.institution_id == user.institution_id,
        )
    )
    if exam_id:
        query = query.filter(Submission.exam_id == exam_id)

    answers = query.all()
    from models import Question
    from services.grading_scope_service import is_external_question
    questions = {q.id: q for q in db.query(Question).filter(Question.id.in_([a.question_id for a in answers])).all()}
    from services.grading_scope_service import is_paper_question
    return [a for a in answers if a.question_id in questions and is_paper_question(questions[a.question_id])]

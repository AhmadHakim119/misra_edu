from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from database import get_db
from schemas.grading_input import ContinueGradeRequest, GradeRequest, ManualMarkRequest
from services.grading_service import process_grading, process_grading_with_policy
from services.extraction_review_service import build_extraction_review
from services.auth_dependencies import require_instructor
from services.job_queue_service import (ACTIVE_JOB_STATUSES, activity_status, create_processing_job,
                                        job_to_dict, lock_grading_paper, retry_processing_job)
from services.inference_profiles import capture_job_profile
from services.audit_service import record_audit_event
from services.grading_scope_service import is_external_question, is_paper_question, is_removed_question
from models import Answer, Exam, GradingRun, ProcessingJob, Question, Student, Submission, User
from schemas.public_results import GradingRunRecord, AnswerRecord

router = APIRouter(prefix="/api", tags=["grading"])


def _manual_exam(db, user, exam_id, *, lock=False):
    scope = db.query(Exam).filter_by(id=exam_id, institution_id=user.institution_id)
    exam = (scope.with_for_update() if lock else scope).one_or_none()
    if exam is None:
        raise HTTPException(404, 'Assessment not found.')
    return exam


@router.get('/exams/{exam_id}/manual-marking')
def manual_marking_index(exam_id: str, db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    exam = _manual_exam(db, user, exam_id)
    questions = db.query(Question).filter_by(exam_id=exam.id, institution_id=user.institution_id).order_by(
        Question.order_index, Question.question_number, Question.id).all()
    number = func.coalesce(Student.student_number, Submission.extracted_student_number)
    papers = db.query(Submission, Student).outerjoin(Student, (Student.id == Submission.student_id) &
        (Student.institution_id == Submission.institution_id)).filter(
        Submission.exam_id == exam.id, Submission.institution_id == user.institution_id).order_by(
        number.is_(None), number, Submission.uploaded_at, Submission.id).all()
    return {'questions': [{'id': q.id, 'number': q.question_number} for q in questions if is_paper_question(q)],
            'papers': [{'id': paper.id, 'name': student.full_name if student else paper.extracted_student_name,
                        'number': student.student_number if student else paper.extracted_student_number}
                       for paper, student in papers]}


def _manual_target(db, user, exam_id, question_id, submission_id, *, lock=False):
    from services.exam_setup_service import require_ready

    exam = _manual_exam(db, user, exam_id, lock=lock)
    papers = db.query(Submission).filter_by(id=submission_id, exam_id=exam.id, institution_id=user.institution_id)
    questions = db.query(Question).filter_by(id=question_id, exam_id=exam.id, institution_id=user.institution_id)
    paper = (papers.with_for_update() if lock else papers).one_or_none()
    question = (questions.with_for_update() if lock else questions).one_or_none()
    if paper is None or question is None or not is_paper_question(question):
        raise HTTPException(404, 'Paper or question not found.')
    require_ready(db, exam.id)
    return question, paper


@router.get('/exams/{exam_id}/manual-marking/{question_id}/papers/{submission_id}')
def get_manual_mark(exam_id: str, question_id: str, submission_id: str,
                    db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    from services.manual_marking_service import marking_row

    question, paper = _manual_target(db, user, exam_id, question_id, submission_id)
    return marking_row(db, question, paper)[1]


@router.put('/exams/{exam_id}/manual-marking/{question_id}/papers/{submission_id}')
def put_manual_mark(exam_id: str, question_id: str, submission_id: str, payload: ManualMarkRequest,
                    db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    from services.manual_marking_service import save_mark

    question, paper = _manual_target(db, user, exam_id, question_id, submission_id, lock=True)
    return save_mark(db, question, paper, user, payload)


def _require_verified_mapping(submission_id: str, db: Session):
    report = build_extraction_review(submission_id, db)
    if not report["readiness"]["bulk_grading_allowed"]:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Verify the extraction mapping before grading.",
                "readiness": report["readiness"],
            },
        )
    return report


@router.post("/grade/{answer_id}", response_model=AnswerRecord)
async def grading_endpoint(
    answer_id: str,
    payload: GradeRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    answer = db.query(Answer).filter(
        Answer.id == answer_id,
        Answer.institution_id == user.institution_id,
    ).first()
    if not answer:
        raise HTTPException(status_code=404, detail="Answer not found")
    question = db.query(Question).filter(Question.id == answer.question_id).first()
    if question and is_removed_question(question):
        raise HTTPException(409, 'This question was removed from the exam. Restore it in Extraction before grading.')
    if question and is_external_question(question):
        raise HTTPException(status_code=409, detail="This question is assessed outside MISRA; it is not an AI zero.")
    _require_verified_mapping(answer.submission_id, db)
    try:
        if payload.mode == "auto":
            result = process_grading_with_policy(answer_id, db)
        else:
            result = process_grading(answer_id, db, mode=payload.mode)
        record_audit_event(
            db,
            institution_id=user.institution_id,
            actor_id=user.id,
            action="answer_graded",
            entity_type="answer",
            entity_id=answer.id,
            details={"mode": payload.mode, "submission_id": answer.submission_id},
        )
        db.commit()
        return result
    except ValueError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error


@router.post("/submissions/{submission_id}/grade", status_code=202)
def grade_submission(
    submission_id: str,
    payload: GradeRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    submission = (
        db.query(Submission).filter(
            Submission.id == submission_id,
            Submission.institution_id == user.institution_id,
        ).first()
    )
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found")
    lock_grading_paper(db, 'grade_submission', submission.id, user.institution_id)
    previous = db.query(ProcessingJob).filter(
        ProcessingJob.institution_id == user.institution_id,
        ProcessingJob.submission_id == submission.id,
        ProcessingJob.job_type == 'grade_submission',
        ProcessingJob.payload['operation'].as_string().is_(None),
    ).order_by(ProcessingJob.created_at.desc()).with_for_update().first()
    if previous:
        if previous.status in ACTIVE_JOB_STATUSES:
            return {'submission_id': submission.id, 'job': job_to_dict(previous)}
        raise HTTPException(409, 'This paper already has a grading job. Open Activity to resume it or review the saved grades.')
    report = _require_verified_mapping(submission.id, db)

    answers = (
        db.query(Answer)
        .join(Question, Question.id == Answer.question_id)
        .filter(Answer.submission_id == submission.id)
        .order_by(Question.order_index.asc())
        .all()
    )
    job, created = create_processing_job(
        db,
        institution_id=submission.institution_id,
        requested_by=user.id,
        job_type="grade_submission",
        submission_id=submission.id,
        progress_total=report["readiness"]["expected_question_count"],
        payload={"mode": payload.mode, "completed_answer_ids": []},
    )
    if created:
        record_audit_event(
            db,
            institution_id=submission.institution_id,
            actor_id=user.id,
            action="grading_job_queued",
            entity_type="submission",
            entity_id=submission.id,
            details={"job_id": job.id, "mode": payload.mode, "answer_count": len(answers)},
        )
        db.commit()
    return {"submission_id": submission.id, "job": job_to_dict(job)}


@router.post('/submissions/{submission_id}/grade/continue', status_code=202)
def continue_grading(submission_id: str, payload: ContinueGradeRequest,
                     db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    if not lock_grading_paper(db, 'grade_submission', submission_id, user.institution_id):
        raise HTTPException(404, 'Submission not found.')
    scope = db.query(ProcessingJob).filter_by(institution_id=user.institution_id,
                                              submission_id=submission_id, job_type='grade_submission')
    source = scope.filter_by(id=payload.from_job_id).with_for_update().first()
    if not source:
        raise HTTPException(404, 'Grading job not found for this paper.')
    selected = capture_job_profile()
    current = source.payload or {}
    existing = scope.filter(ProcessingJob.payload['continued_from_job_id'].as_string() == source.id).with_for_update().first()
    if existing:
        if (existing.payload or {}).get('_inference_profile') != selected:
            raise HTTPException(409, 'This paper already has a continuation with a different AI setup. Open the latest job in Activity.')
        return {'submission_id': submission_id, 'job': job_to_dict(existing)}
    if (source.status in ACTIVE_JOB_STATUSES and current.get('continued_with_current_profile')
            and current.get('_inference_profile') == selected):
        return {'submission_id': submission_id, 'job': job_to_dict(source)}
    previous_status = activity_status(source)
    if previous_status not in {'failed', 'stopped', 'paused', 'cancelled'} or current.get('operation'):
        raise HTTPException(409, 'Pause or stop whole-paper grading, or wait for it to fail, before changing its AI setup.')
    if scope.filter(ProcessingJob.id != source.id, ProcessingJob.status.in_(ACTIVE_JOB_STATUSES)).first():
        raise HTTPException(409, 'Another grading job is already active for this paper. Open Activity to follow it.')

    report = _require_verified_mapping(submission_id, db)
    saved_ids = [row['answer']['id'] for row in report['questions'] if row.get('answer') and
                 (row['answer'].get('score') is not None or row['answer'].get('teacher_override_score') is not None)]
    if len(saved_ids) == len(report['questions']):
        raise HTTPException(409, 'Every paper answer already has a saved grade.')

    source.payload = {**current, '_inference_profile': selected, 'continued_with_current_profile': True,
                      'completed_answer_ids': saved_ids}
    source.payload = {key: value for key, value in source.payload.items()
                      if key not in {'activity_control', 'grading_stop_requested', '_pause_cancelled_dispatch',
                                     'manual_marking_answer_ids'}}
    source.error_message = None
    db.flush()
    try:
        job = retry_processing_job(source, db)
    except ValueError as error:
        db.rollback()
        raise HTTPException(409, str(error)) from error
    record_audit_event(db, institution_id=user.institution_id, actor_id=user.id,
        action='grading_job_continued', entity_type='processing_job', entity_id=job.id,
        details={'previous_status': previous_status,
                 'previous_profile': (current.get('_inference_profile') or {}).get('id'),
                 'profile': selected['id'], 'preserved_answer_count': len(saved_ids)})
    db.commit()
    return {'submission_id': submission_id, 'job': job_to_dict(job)}


@router.get("/answers/{answer_id}/grading-runs", response_model=list[GradingRunRecord])
async def get_grading_runs(
    answer_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    answer = db.query(Answer).filter(
        Answer.id == answer_id,
        Answer.institution_id == user.institution_id,
    ).first()
    if not answer:
        raise HTTPException(status_code=404, detail="Answer not found")
    return (
        db.query(GradingRun)
        .filter(GradingRun.answer_id == answer_id)
        .order_by(GradingRun.created_at.asc())
        .all()
    )

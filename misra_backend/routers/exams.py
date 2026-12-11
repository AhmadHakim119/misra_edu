import json
from pathlib import Path

from fastapi import APIRouter, File, UploadFile, Form, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from database import get_db
from models import (
    Submission,
    Exam,
    Answer,
    Question,
    Course,
    User,
    RubricVersion,
    QuestionGradingPolicy,
    ScanIntake,
    Student,
)
from services.auth_dependencies import require_instructor
from services.audit_service import record_audit_event
from services import exam_template_service, scan_intake_service
from services.grading_scope_service import active_questions, is_paper_question
from services.ocr_service import create_submissions_from_stored_upload
from services.job_queue_service import create_processing_job, dispatch_processing_job, job_to_dict
from services.upload_security_service import (
    UploadValidationError,
    remove_stored_uploads,
    store_validated_batch,
    store_validated_upload,
    upload_limits,
)
from models import Batch
from typing import Optional, Annotated
from schemas.course_input import CourseCreateRequest
from schemas.exam_input import ExamCreateRequest, ExamDuplicateRequest
from schemas.public_results import SubmissionRecord

router = APIRouter(prefix="/api", tags=["exams"])

UPLOAD_DIR = "storage/uploads"


def _visible_courses(db: Session, user: User):
    """Return the institution's shared assessment workspace.

    MISRA's current instructor model is institution-scoped: authenticated
    instructors can work with their institution's courses, while ``teacher_id``
    remains the attribution for who created a course. Course/section-level
    permissions are a later multi-instructor administration feature.
    """
    return db.query(Course).filter(Course.institution_id == user.institution_id)


def _owned_exam(exam_id: str, db: Session, user: User) -> Exam | None:
    query = db.query(Exam).join(Course, Course.id == Exam.course_id).filter(
        Exam.id == exam_id,
        Exam.institution_id == user.institution_id,
    )
    return query.first()


@router.get("/courses")
def list_courses(db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    return _visible_courses(db, user).order_by(Course.created_at.desc()).all()


@router.post("/courses", status_code=201)
def create_course(
    payload: CourseCreateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    course_code = payload.course_code.strip()
    title = payload.title.strip()
    term = payload.term.strip() if payload.term and payload.term.strip() else None
    instructor_name = (
        payload.instructor_name.strip()
        if payload.instructor_name and payload.instructor_name.strip()
        else None
    )
    if not course_code or not title:
        raise HTTPException(status_code=422, detail="Course code and title are required")

    duplicate = db.query(Course).filter(
        Course.institution_id == user.institution_id,
        Course.course_code == course_code,
        Course.title == title,
        Course.term == term,
    ).first()
    if duplicate:
        raise HTTPException(
            status_code=409,
            detail="This course already exists for the selected institution and term",
        )

    course = Course(
        institution_id=user.institution_id,
        teacher_id=user.id,
        instructor_name=instructor_name or user.full_name,
        course_code=course_code,
        title=title,
        term=term,
    )
    db.add(course)
    db.flush()
    record_audit_event(
        db,
        institution_id=user.institution_id,
        actor_id=user.id,
        action="course_created",
        entity_type="course",
        entity_id=course.id,
        details={"course_code": course.course_code},
    )
    db.commit()
    db.refresh(course)
    return course


@router.post("/exams", status_code=201)
def create_exam(
    payload: ExamCreateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    course = _visible_courses(db, user).filter(Course.id == payload.course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")

    exam = Exam(
        institution_id=course.institution_id,
        course_id=course.id,
        title=payload.title.strip(),
        language=payload.language,
    )
    db.add(exam)
    db.flush()
    record_audit_event(
        db,
        institution_id=user.institution_id,
        actor_id=user.id,
        action="assessment_created",
        entity_type="exam",
        entity_id=exam.id,
        details={"course_id": course.id, "language": exam.language},
    )
    db.commit()
    db.refresh(exam)
    return exam


@router.get("/exams")
def list_exams(db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    """Return the assessment catalog needed by the instructor workspace.

    This intentionally exposes persisted records only. The frontend never needs
    to invent exam names, course codes, or dashboard counts.
    """
    query = db.query(Exam).join(Course, Course.id == Exam.course_id).filter(
        Exam.institution_id == user.institution_id
    )
    exams = query.order_by(Exam.created_at.desc()).all()
    catalog = []
    approved_counts = dict(db.query(Question.exam_id, func.count(Question.id)).join(
        RubricVersion, Question.active_rubric_version_id == RubricVersion.id
    ).join(Exam, Question.exam_id == Exam.id).filter(
        Exam.institution_id == user.institution_id,
        RubricVersion.question_id == Question.id, RubricVersion.status == "approved"
    ).group_by(Question.exam_id).all())

    for exam in exams:
        course = db.query(Course).filter(Course.id == exam.course_id).first()
        submission_count = (
            db.query(Submission).filter(Submission.exam_id == exam.id).count()
        )
        questions = active_questions(db.query(Question).filter(Question.exam_id == exam.id).all())
        question_count = len(questions)
        paper_question_ids = [question.id for question in questions if is_paper_question(question)]
        review_count = (
            db.query(Answer)
            .join(Submission, Answer.submission_id == Submission.id)
            .filter(Submission.exam_id == exam.id, Answer.needs_review.is_(True),
                    Answer.question_id.in_(paper_question_ids))
            .count()
        )
        catalog.append(
            {
                "id": exam.id,
                "institution_id": exam.institution_id,
                "course_id": exam.course_id,
                "course_code": course.course_code if course else None,
                "course_title": course.title if course else None,
                "term": course.term if course else None,
                "title": exam.title,
                "language": exam.language,
                "created_at": exam.created_at,
                "question_count": question_count,
                "approved_question_count": approved_counts.get(exam.id, 0),
                "submission_count": submission_count,
                "review_count": review_count,
            }
        )

    return catalog


@router.post("/exams/{exam_id}/duplicate", status_code=201)
def duplicate_exam(
    exam_id: str,
    payload: ExamDuplicateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    """Reuse an assessment structure without copying student work or grades."""
    source_exam = _owned_exam(exam_id, db, user)
    if not source_exam:
        raise HTTPException(status_code=404, detail="Assessment not found")

    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="Assessment title is required")

    duplicate = Exam(
        institution_id=source_exam.institution_id,
        course_id=source_exam.course_id,
        title=title,
        language=source_exam.language,
    )
    db.add(duplicate)
    db.flush()

    source_questions = (
        db.query(Question)
        .filter(Question.exam_id == source_exam.id)
        .order_by(Question.order_index.asc(), Question.question_number.asc())
        .all()
    )
    copied_rubrics = 0
    copied_policies = 0

    from services.grading_scope_service import active_questions
    for source_question in active_questions(source_questions):
        question = Question(
            institution_id=source_question.institution_id,
            exam_id=duplicate.id,
            question_number=source_question.question_number,
            question_text=source_question.question_text,
            max_score=source_question.max_score,
            rubric_json=source_question.rubric_json,
            order_index=source_question.order_index,
            language=source_question.language,
        )
        db.add(question)
        db.flush()

        if payload.include_rubrics:
            source_version = None
            if source_question.active_rubric_version_id:
                source_version = db.query(RubricVersion).filter(
                    RubricVersion.id == source_question.active_rubric_version_id,
                    RubricVersion.question_id == source_question.id,
                    RubricVersion.status == "approved",
                ).first()
            if source_version:
                version = RubricVersion(
                    question_id=question.id,
                    version_number=1,
                    schema_version=source_version.schema_version,
                    rubric_json=source_version.rubric_json,
                    grading_approach=source_version.grading_approach,
                    source="imported",
                    status="approved",
                    change_summary=f"Reused from assessment {source_exam.title}.",
                    created_by=user.id,
                    approved_by=user.id,
                    approved_at=source_version.approved_at,
                )
                db.add(version)
                db.flush()
                question.active_rubric_version_id = version.id
                question.rubric_json = version.rubric_json
                copied_rubrics += 1

        if payload.include_grading_policies:
            source_policy = db.query(QuestionGradingPolicy).filter(
                QuestionGradingPolicy.question_id == source_question.id
            ).first()
            if source_policy:
                db.add(QuestionGradingPolicy(
                    question_id=question.id,
                    mode=source_policy.mode,
                    audit_rate=source_policy.audit_rate,
                    min_validated_samples=source_policy.min_validated_samples,
                    material_absolute_points=source_policy.material_absolute_points,
                    material_relative_ratio=source_policy.material_relative_ratio,
                    enabled=source_policy.enabled,
                    notes=source_policy.notes,
                ))
                copied_policies += 1

    record_audit_event(
        db,
        institution_id=user.institution_id,
        actor_id=user.id,
        action="assessment_duplicated",
        entity_type="exam",
        entity_id=duplicate.id,
        details={
            "source_exam_id": source_exam.id,
            "question_count": len(source_questions),
            "rubric_count": copied_rubrics,
            "policy_count": copied_policies,
        },
    )
    db.commit()
    db.refresh(duplicate)
    return {
        "exam": duplicate,
        "question_count": len(source_questions),
        "rubric_count": copied_rubrics,
        "policy_count": copied_policies,
    }

@router.post("/upload-exam", status_code=202)
async def upload_exam(
    exam_id: str = Form(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    exam = _owned_exam(exam_id, db, user)
    if not exam:
        raise HTTPException(status_code=404, detail=f"Exam {exam_id} not found")

    from services.exam_setup_service import require_ready
    require_ready(db, exam_id)
    try:
        stored = await store_validated_upload(file, UPLOAD_DIR, allow_docx=True)
    except UploadValidationError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error

    try:
        template = exam_template_service.current_template(db, exam.id)
        if template is not None and stored.extension != '.pdf':
            raise HTTPException(422, 'This assessment uses a blank template. Upload the student paper as a PDF.')
        if template is not None:
            from starlette.concurrency import run_in_threadpool
            if stored.page_count > len(template.manifest['pages']):
                raise HTTPException(409, 'Preview and confirm a combined scan in batch upload.')
            try:
                await run_in_threadpool(scan_intake_service.check_template_paper, stored.path, stored.page_count)
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
        submission = Submission(
            institution_id=exam.institution_id,
            exam_id=exam.id,
            original_file_path=str(stored.path),
            page_count=stored.page_count,
            status="uploaded",
        )
        db.add(submission)
        exam_template_service.bind_template(db, template, [submission])
        db.commit()
        db.refresh(submission)
    except Exception:
        db.rollback()
        remove_stored_uploads([stored])
        raise

    job, created = create_processing_job(
        db,
        institution_id=exam.institution_id,
        requested_by=user.id,
        job_type="ocr_submission",
        submission_id=submission.id,
        progress_total=submission.page_count,
    )
    record_audit_event(
        db,
        institution_id=exam.institution_id,
        actor_id=user.id,
        action="paper_uploaded",
        entity_type="submission",
        entity_id=submission.id,
        details={
            "exam_id": exam.id,
            "page_count": submission.page_count,
            "job_id": job.id,
            "job_created": created,
        },
    )
    db.commit()
    # Commits expire ORM attributes. Materialize the public record explicitly;
    # generic ORM encoding can otherwise return {} after the audit commit.
    return {"submission": SubmissionRecord.model_validate(submission).model_dump(),
            "job": job_to_dict(job)}


@router.post("/upload-batch", status_code=202)
async def upload_batch(
    exam_id: str = Form(...),
    files: list[UploadFile] = File(...),
    pages_per_student: Optional[int] = Form(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
    page_ranges: Annotated[Optional[str], Form()] = None,
    template_id: Annotated[Optional[str], Form()] = None,
):
    exam = _owned_exam(exam_id, db, user)
    if not exam:
        raise HTTPException(status_code=404, detail=f"Exam {exam_id} not found")
    if pages_per_student is not None and pages_per_student <= 0:
        raise HTTPException(status_code=422, detail="pages_per_student must be a positive integer")
    single_limits = upload_limits()
    if pages_per_student is not None and pages_per_student > single_limits.max_pdf_pages:
        raise HTTPException(413, f"Pages per student exceeds the {single_limits.max_pdf_pages}-page single-paper limit.")

    from services.exam_setup_service import require_ready
    require_ready(db, exam_id)
    try:
        stored_uploads = await store_validated_batch(files, UPLOAD_DIR,
            limits=upload_limits(split_batch=pages_per_student is not None or page_ranges is not None),
            allow_docx=pages_per_student is None and page_ranges is None)
    except UploadValidationError as error:
        detail = error.detail
        if pages_per_student is None and detail.startswith('PDF contains ') and error.status_code == 413:
            detail += '. Set pages per student to split a combined class PDF.'
        raise HTTPException(status_code=error.status_code, detail=detail) from error

    all_submissions = []
    generated_paths: list[str] = []
    disposable_sources = []
    try:
        template = exam_template_service.current_template(db, exam.id)
        if template_id is not None and (template is None or template.id != template_id):
            raise HTTPException(409, 'The exam template changed. Review the scan split against the current template.')
        if template is not None and (len(stored_uploads) == 1 or page_ranges is not None or pages_per_student is not None):
            raise HTTPException(409, 'Preview and confirm this combined scan against the saved template before uploading.')
        if template is not None and any(stored.extension != '.pdf' for stored in stored_uploads):
            raise HTTPException(422, 'This assessment uses a blank template. Upload student papers as PDFs.')
        if template is not None:
            from starlette.concurrency import run_in_threadpool
            for stored in stored_uploads:
                if stored.page_count > len(template.manifest['pages']):
                    raise HTTPException(409, 'Preview and confirm this combined scan against the saved template before uploading.')
                try:
                    await run_in_threadpool(scan_intake_service.check_template_paper, stored.path, stored.page_count)
                except ValueError as error:
                    raise HTTPException(422, str(error)) from error
        batch = Batch(
            institution_id=exam.institution_id,
            exam_id=exam.id,
            total_count=0,
            status="queued",
        )
        db.add(batch)
        db.flush()

        for stored in stored_uploads:
            if page_ranges is not None:
                from services.batch_split_service import split_ranges, validate_ranges
                if len(stored_uploads)!=1 or stored.extension!='.pdf' or pages_per_student is not None:raise HTTPException(422,'Custom page ranges require one PDF and no pages-per-student setting.')
                try:
                    ranges=validate_ranges(json.loads(page_ranges),stored.page_count)
                    if any(last-first+1>single_limits.max_pdf_pages for first,last in ranges):raise HTTPException(413,f'Each student paper must contain at most {single_limits.max_pdf_pages} pages.')
                    paths=split_ranges(stored,ranges)
                except (ValueError,TypeError) as error:raise HTTPException(422,str(error)) from error
                generated_paths.extend(paths)
                for path,pair in zip(paths,ranges):
                    submission=Submission(institution_id=exam.institution_id,exam_id=exam.id,batch_id=batch.id,original_file_path=path,page_count=pair[1]-pair[0]+1,status='uploaded')
                    db.add(submission);all_submissions.append(submission)
                disposable_sources.append(stored)
                continue
            submissions, paths, source_is_retained = create_submissions_from_stored_upload(
                exam_id=exam.id,
                institution_id=exam.institution_id,
                batch_id=batch.id,
                stored_upload=stored,
                pages_per_student=pages_per_student,
                db=db,
            )
            all_submissions.extend(submissions)
            generated_paths.extend(paths)
            if not source_is_retained:
                disposable_sources.append(stored)

        batch.total_count = len(all_submissions)
        exam_template_service.bind_template(db, template, all_submissions)
        db.commit()
        db.refresh(batch)
    except Exception:
        db.rollback()
        remove_stored_uploads(stored_uploads)
        for path in generated_paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass
        raise

    remove_stored_uploads(disposable_sources)

    submission_ids = [submission.id for submission in all_submissions]
    job, created = create_processing_job(
        db,
        institution_id=exam.institution_id,
        requested_by=user.id,
        job_type="ocr_batch",
        batch_id=batch.id,
        progress_total=len(all_submissions),
        payload={"submission_ids": submission_ids},
    )

    record_audit_event(
        db,
        institution_id=exam.institution_id,
        actor_id=user.id,
        action="paper_batch_uploaded",
        entity_type="batch",
        entity_id=batch.id,
        details={
            "exam_id": exam.id,
            "submission_count": len(all_submissions),
            "job_id": job.id,
            "job_created": created,
        },
    )
    db.commit()

    return {
        "batch_id": batch.id,
        "total_submissions": len(all_submissions),
        "status": batch.status,
        "job": job_to_dict(job),
    }

@router.post("/submissions/{submission_id}/promote-unmatched")
def promote_unmatched_segments(
    submission_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    submission = db.query(Submission).filter(
        Submission.id == submission_id,
        Submission.institution_id == user.institution_id,
    ).first()
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found")
    if not submission.unmatched_segments:
        return {"promoted": 0, "still_unmatched": 0}

    questions = db.query(Question).filter(Question.exam_id == submission.exam_id).all()
    from services.grading_scope_service import active_questions
    questions = active_questions(questions)
    exact_lookup = {q.question_number: q.id for q in questions}

    still_unmatched = []
    promoted_count = 0

    for segment in submission.unmatched_segments:
        if segment.get("excluded_reason"):
            still_unmatched.append(segment)
            continue
        question_id = exact_lookup.get(segment.get("question_number"))
        if not question_id:
            still_unmatched.append(segment)
            continue

        existing = db.query(Answer).filter(
            Answer.submission_id == submission.id,
            Answer.question_id == question_id
        ).first()

        if existing:
            existing.raw_ocr_text = f"{existing.raw_ocr_text}\n{segment['text']}"
            existing.ocr_legibility = segment.get("legibility")
            existing.ocr_raw_response = segment
        else:
            answer = Answer(
                institution_id=submission.institution_id,
                submission_id=submission.id,
                question_id=question_id,
                raw_ocr_text=segment["text"],
                ocr_legibility=segment.get("legibility"),
                ocr_raw_response=segment
            )
            db.add(answer)
            db.flush()

        promoted_count += 1

    submission.unmatched_segments = still_unmatched if still_unmatched else None
    db.commit()
    return {"promoted": promoted_count, "still_unmatched": len(still_unmatched)}


@router.post('/exams/{exam_id}/batch-split-preview')
async def preview_batch_split(
    exam_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
    save_for_confirmation: Annotated[bool, Form()] = False,
):
    if not _owned_exam(exam_id,db,user):raise HTTPException(404,'Exam not found')
    from services.batch_split_service import analyze_pdf, analyze_with_template
    from starlette.concurrency import run_in_threadpool
    if save_for_confirmation:
        scan_intake_service.require_schema(db)
    stored=[]
    try:
        stored=await store_validated_batch([file],UPLOAD_DIR,limits=upload_limits(split_batch=True))
        if stored[0].extension!='.pdf':raise HTTPException(422,'Automatic grouping requires one combined PDF.')
        version = exam_template_service.current_template(db, exam_id)
        if version is not None:
            try:
                template, blank_pdf = exam_template_service.load_saved_template(version)
            except (OSError, ValueError) as error:
                raise HTTPException(410, 'The blank template PDF could not be verified.') from error
            if template.institution_id != user.institution_id:
                raise HTTPException(404, 'Exam template not found')
            proposal = await run_in_threadpool(analyze_with_template, stored[0].path, stored[0].page_count,
                                               template, blank_pdf, fingerprint_pages=save_for_confirmation)
            proposal.update(template_id=version.id, template_version=version.version_number)
            if save_for_confirmation:
                digest = await run_in_threadpool(scan_intake_service.scan_digest, stored[0].path)
                ids = await run_in_threadpool(scan_intake_service.page_student_ids, stored[0].path, scan_scope=digest)
                proposal['page_student_ids'] = ids
                proposal['ownership_issues'] = scan_intake_service.ownership_issues(ids, proposal['page_ranges'])
                intake = ScanIntake(template_id=version.id, scan_sha256=digest, proposal=proposal)
                db.add(intake)
                db.commit()
                return scan_intake_service.describe_preview(intake)
            return proposal
        if save_for_confirmation:
            raise HTTPException(422, 'Confirm a blank exam template before saving a scan preview.')
        return await run_in_threadpool(analyze_pdf,stored[0].path)
    except UploadValidationError as error:raise HTTPException(error.status_code,error.detail) from error
    except ValueError as error:raise HTTPException(422,str(error)) from error
    except HTTPException:raise
    except Exception as error:raise HTTPException(502,'Could not determine student boundaries. Enter pages per student or upload separate student files; no papers were created.') from error
    finally:remove_stored_uploads(stored)


@router.get('/exams/{exam_id}/batch-split-preview/{preview_id}')
def get_saved_batch_preview(exam_id: str, preview_id: str, db: Session = Depends(get_db),
                           user: User = Depends(require_instructor)):
    if not _owned_exam(exam_id, db, user):
        raise HTTPException(404, 'Exam not found.')
    scan_intake_service.require_schema(db)
    return scan_intake_service.describe_preview(scan_intake_service.get_preview(db, exam_id, preview_id))


@router.post('/exams/{exam_id}/batch-split-preview/{preview_id}/confirm', status_code=202)
async def confirm_batch_preview(
    exam_id: str, preview_id: str,
    file: Annotated[UploadFile, File()], page_ranges: Annotated[str, Form()],
    ownership_confirmed: Annotated[bool, Form()], db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
    manual_marking: Annotated[bool, Form()] = False,
):
    from starlette.concurrency import run_in_threadpool

    exam = _owned_exam(exam_id, db, user)
    if not exam:
        raise HTTPException(404, 'Exam not found.')
    if not ownership_confirmed:
        raise HTTPException(422, 'Check the page order and verify which student owns each page before confirming.')
    try:
        ranges = json.loads(page_ranges)
    except json.JSONDecodeError as error:
        raise HTTPException(422, 'Submit the page ranges as a JSON array of start and end page numbers.') from error
    scan_intake_service.require_schema(db)
    scan_intake_service.get_preview(db, exam_id, preview_id)
    stored = []
    try:
        stored = await store_validated_batch([file], UPLOAD_DIR, limits=upload_limits(split_batch=True))
        if stored[0].extension != '.pdf':
            raise HTTPException(422, 'Confirm the original combined PDF.')
        batch, job, created = await run_in_threadpool(
            scan_intake_service.confirm_preview, db, exam, user, preview_id, stored[0], ranges,
            manual_marking=manual_marking,
        )
        if created:
            # The committed intake owns the combined PDF even if queue dispatch fails.
            stored = []
            if job is not None:
                job = await run_in_threadpool(dispatch_processing_job, job, db)
        return {'batch_id': batch.id, 'total_submissions': batch.total_count,
                'status': batch.status, 'job': job_to_dict(job) if job is not None else None}
    except UploadValidationError as error:
        raise HTTPException(error.status_code, error.detail) from error
    finally:
        remove_stored_uploads(stored)


@router.get('/exams/{exam_id}/batch-split-preview/{preview_id}/roster')
def scan_preview_roster(exam_id: str, preview_id: str, db: Session = Depends(get_db),
                        user: User = Depends(require_instructor)):
    exam = _owned_exam(exam_id, db, user)
    if not exam:
        raise HTTPException(404, 'Exam not found.')
    scan_intake_service.require_schema(db)
    scan_intake_service.get_preview(db, exam_id, preview_id)
    students = db.scalars(scan_intake_service.roster_query(exam).order_by(Student.full_name, Student.id))
    return [{'id': student.id, 'number': student.student_number, 'name': student.full_name} for student in students]


@router.put('/exams/{exam_id}/batch-split-preview/{preview_id}/papers/{first}/ownership')
async def verify_scan_paper(
    exam_id: str, preview_id: str, first: int, student_id: Annotated[str, Form(min_length=1, max_length=36)],
    file: Annotated[UploadFile, File()], reference_confirmed: Annotated[bool, Form()],
    db: Session = Depends(get_db), user: User = Depends(require_instructor),
):
    from starlette.concurrency import run_in_threadpool

    exam = _owned_exam(exam_id, db, user)
    if not exam:
        raise HTTPException(404, 'Exam not found.')
    if not reference_confirmed:
        raise HTTPException(422, 'Confirm the reference is an independently verified copy for this roster student.')
    scan_intake_service.require_schema(db)
    scan_intake_service.get_preview(db, exam_id, preview_id)
    stored = None
    try:
        stored = await store_validated_upload(file, UPLOAD_DIR)
        return await run_in_threadpool(scan_intake_service.verify_raster_paper,
                                       db, exam, user, preview_id, first, student_id, stored)
    except UploadValidationError as error:
        raise HTTPException(error.status_code, error.detail) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    finally:
        if stored is not None:
            remove_stored_uploads([stored])

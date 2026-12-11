"""Question-first instructor marks on the saved paper and approved rubric."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import inspect, or_, select

from models import Answer, ExamTemplateVersion, ProcessingJob, ScanIntake, SubmissionTemplate
from schemas.rubric_v2 import exact_credit_marks, mark_hundredths
from services.answer_key_service import resolve_answer_key
from services.audit_service import record_audit_event
from services.extraction_review_service import build_extraction_review
from services.job_queue_service import ACTIVE_JOB_STATUSES
from services.review_state_service import current_manual_mark, review_token
from services.rubric_version_service import get_effective_rubric
from services.scan_intake_service import confirmed_intake, grading_ownership_blocker, scan_digest
from services.template_review_service import TEMPLATE_STOP


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def template_pages(db, submission, question):
    """Use ordered template pages only for a paper from a confirmed scan intake."""
    if not submission.batch_id or not inspect(db.connection()).has_table('scan_intakes'):
        return []
    version = db.scalar(select(ExamTemplateVersion).join(SubmissionTemplate).where(
        SubmissionTemplate.submission_id == submission.id, ExamTemplateVersion.exam_id == submission.exam_id))
    if version is None:
        return []
    intake = db.scalar(confirmed_intake(submission, version.id, ScanIntake))
    if intake is None or not intake.confirmation:
        return []
    return [{'index': index, 'box': region['box'], 'origin': 'template'}
            for index, page in enumerate(version.manifest['pages']) if index < submission.page_count
            for region in page.get('regions', []) if region['question_number'] == question.question_number]


def marking_row(db, question, submission, *, lock=False):
    from schemas.ocr_evidence import NormalizedBoundingBox

    query = db.query(Answer).filter_by(submission_id=submission.id, question_id=question.id,
                                       institution_id=submission.institution_id)
    answer = (query.with_for_update().populate_existing() if lock else query).one_or_none()
    try:
        rubric, version = get_effective_rubric(question, db)
        key = resolve_answer_key(question, db, rubric)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error

    blocker = grading_ownership_blocker(db, submission)
    if submission.error_message == TEMPLATE_STOP:
        blocker = 'Resolve the template findings in Extraction before marking this paper.'
    scope = ProcessingJob.submission_id == submission.id
    if submission.batch_id:
        scope = or_(scope, ProcessingJob.batch_id == submission.batch_id)
    running = db.scalar(select(ProcessingJob.id).where(
        scope, ProcessingJob.institution_id == submission.institution_id,
        ProcessingJob.status.in_(ACTIVE_JOB_STATUSES),
        ProcessingJob.job_type.in_(('ocr_submission', 'ocr_batch', 'grade_submission'))).limit(1))
    if running or submission.status in ('extracting', 'grading'):
        blocker = blocker or 'Wait for this paper’s active job to finish before marking.'

    references = []
    source_ids = []
    if answer is not None and not blocker:
        report = build_extraction_review(submission.id, db)
        row = next((item for item in report['questions'] if item['question']['id'] == question.id), None)
        if row:
            for source in row['sources']:
                if not 0 <= source['page_index'] < submission.page_count:
                    continue
                box = source.get('ocr_segment', {}).get('bounding_box')
                try:
                    bounds = NormalizedBoundingBox.model_validate(box).model_dump() if box else None
                except ValueError:
                    bounds = None
                references.append({'index': source['page_index'], 'box': bounds, 'origin': 'mapped'})
                source_ids.append(source['id'])
    if not references and not blocker:
        references = template_pages(db, submission, question)
    if not references:
        blocker = blocker or 'Locate this answer on the original paper in Extraction before marking.'
    try:
        file_sha = scan_digest(Path(submission.original_file_path)) if not blocker else None
    except OSError:
        file_sha = None
        blocker = 'The original paper could not be read.'

    reference_text = key.get('reference_text')
    definition = digest([question.question_text, version, rubric, key.get('id'), reference_text])
    current = current_manual_mark(answer)
    score = (answer.teacher_override_score if answer.teacher_override_score is not None else answer.score) if answer else None
    public_mark = ({key: current[key] for key in ('marks', 'score', 'notes')}
                   if current and current['definition'] == definition else None)
    return answer, {
        'question_id': question.id, 'submission_id': submission.id, 'question_text': question.question_text,
        'rubric': rubric, 'rubric_version_id': version, 'reference_text': reference_text,
        'pages': references, 'blocker': blocker, 'recorded_score': score,
        'manual_mark': public_mark,
        'token': digest([definition, submission.id, submission.student_id, file_sha, references, source_ids,
                         review_token(answer) if answer else None]),
    }, definition, file_sha


def save_mark(db, question, submission, user, payload):
    answer, row, definition, file_sha = marking_row(db, question, submission, lock=True)
    if row['blocker']:
        raise HTTPException(409, row['blocker'])
    if row['token'] != payload.token:
        raise HTTPException(409, 'The rubric, paper, or saved mark changed. Reload this paper before saving.')
    rubric = row['rubric']
    criteria = {item['id']: item for item in rubric['criteria']}
    if set(payload.marks) != set(criteria):
        raise HTTPException(422, 'Enter a mark for each approved criterion.')
    try:
        marks = {key: mark_hundredths(value) for key, value in payload.marks.items()}
        for key, mark in marks.items():
            criterion = criteria[key]
            maximum = mark_hundredths(criterion['points'])
            if not 0 <= mark <= maximum:
                raise ValueError('Each mark must be within its criterion’s point range.')
            if rubric.get('scoring_contract') == 'exact':
                allowed = {mark_hundredths(value) for value in exact_credit_marks(criterion)}
                if mark not in allowed:
                    raise ValueError('Choose an approved credit level for each criterion.')
            elif criterion.get('scoring_type') == 'binary' or criterion.get('partial_credit_allowed') is False:
                if mark not in (0, maximum):
                    raise ValueError('This criterion allows full credit or zero.')
        if sum(marks.values()) > mark_hundredths(question.max_score):
            raise ValueError('The criterion total exceeds the question maximum.')
    except ValueError as error:
        raise HTTPException(422, str(error)) from error

    if answer is None:
        answer = Answer(institution_id=submission.institution_id, submission_id=submission.id, question_id=question.id)
        db.add(answer)
    score = sum(marks.values()) / 100
    reviewed = datetime.now().replace(microsecond=0)
    events = dict(answer.review_reasons or {})
    history = list(events.get('manual_marks', []))
    record = {'id': uuid4().hex, 'definition': definition, 'marks': {key: value / 100 for key, value in marks.items()},
              'score': score, 'notes': payload.notes, 'reviewed_by': user.id, 'reviewed_at': reviewed.isoformat(),
              'rubric': rubric, 'rubric_version_id': row['rubric_version_id'], 'paper_sha256': file_sha,
              'pages': row['pages']}
    history.append(record)
    answer.review_reasons = {**events, 'manual_marks': history}
    answer.teacher_override_score = score
    if answer.max_score is None:
        answer.max_score = question.max_score
    answer.teacher_notes = payload.notes or None
    answer.reviewed_by = user.id
    answer.reviewed_at = reviewed
    answer.needs_review = False
    answer.review_status = 'overridden'
    if answer.grading_raw_response:
        answer.grading_raw_response = {key: value for key, value in answer.grading_raw_response.items()
                                      if key not in {'applied_review_label_id', 'review_reopened', 'guide_review_required'}}
    db.flush()
    record_audit_event(db, institution_id=submission.institution_id, actor_id=user.id, action='question_marked_manually',
                       entity_type='answer', entity_id=answer.id,
                       details={'rubric_version_id': row['rubric_version_id'], 'score': score})
    db.commit()
    return marking_row(db, question, submission)[1]

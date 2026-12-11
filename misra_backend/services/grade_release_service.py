"""Build a release once from instructor-reviewed marks and the approved guide."""
from collections import defaultdict
from hashlib import sha256

from sqlalchemy import or_, select

from models import Answer, Batch, GradeReleasePdfChunk, ProcessingJob, Submission
from services.assessment_guide_service import review_guide
from services.grade_export_service import build_csv, build_export_preflight, build_grade_export, safe_filename
from services.review_state_service import current_manual_mark


PDF_CHUNK_BYTES = 1024 * 1024


def release_snapshot(db, exam, identifier):
    active = db.scalar(select(ProcessingJob.id).where(
        ProcessingJob.institution_id == exam.institution_id,
        ProcessingJob.status.in_(('queued', 'processing', 'retrying')),
        or_(ProcessingJob.submission_id.in_(select(Submission.id).where(Submission.exam_id == exam.id)),
            ProcessingJob.batch_id.in_(select(Batch.id).where(Batch.exam_id == exam.id))),
    ).limit(1))
    if active:
        raise ValueError('Wait for active paper jobs to finish before releasing grades.')
    export = build_grade_export(exam.id, exam.institution_id, db)
    preflight = build_export_preflight(export, identifier)
    if not export.rows or preflight['counts']['ready'] != len(export.rows):
        raise ValueError('Resolve all Blackboard preflight blockers before releasing grades.')
    guide = review_guide(db, exam)
    if guide['errors'] or guide['pending_count'] or any(
        q['rubric_status'] != 'approved' or q['needs_rubric_draft'] for q in guide['questions']
    ):
        raise ValueError('Approve the assessment guide before releasing grades.')

    papers = {p.id: p for p in db.scalars(select(Submission).where(Submission.exam_id == exam.id))}
    if any(not p.student_id or p.identity_status != 'matched' for p in papers.values()):
        raise ValueError('Verify each paper against the roster before releasing grades.')
    questions = {q['question_number']: q for q in guide['questions']}
    answers = {(a.submission_id, a.question_id): a for a in db.scalars(
        select(Answer).join(Submission, Answer.submission_id == Submission.id).where(Submission.exam_id == exam.id))}
    for row in export.question_rows:
        question = questions[row['question_number']]
        answer = answers[row['submission_id'], question['question_id']]
        if not answer.reviewed_by or answer.review_status not in {'approved', 'overridden'}:
            raise ValueError('Save an instructor decision for each answer before releasing grades.')
        if not 0 <= row['score'] <= row['max_score']:
            raise ValueError('A recorded mark is outside the approved question scale.')
        mark = current_manual_mark(answer)
        row.update(answer_id=answer.id, reviewed_by=answer.reviewed_by,
                   rubric_version_id=question['rubric_version_id'],
                   manual_criterion_marks=mark['marks'] if mark else None)

    csv, omitted = build_csv(export, 'blackboard', identifier)
    assert omitted == 0
    return {'identifier': identifier, 'title': exam.title, 'guide_token': guide['review_token'],
            'rubrics': [{k: q[k] for k in ('question_id', 'question_number', 'rubric_version_id', 'rubric')}
                        for q in guide['questions']],
            'rows': export.rows, 'question_rows': export.question_rows, 'grading_scope': export.grading_scope,
            'filename': f'{safe_filename(exam.title)}-released-blackboard.csv', 'csv': csv.decode('utf-8')}


def store_marked_pdfs(db, release):
    from services.marked_pdf_service import build_marked_pdf

    questions = defaultdict(list)
    rubrics = {rubric['question_number']: rubric['rubric'] for rubric in release.snapshot['rubrics']}
    paper_only = (release.snapshot['grading_scope'] or {}).get('kind') == 'paper_only'
    for row in release.snapshot['question_rows']:
        questions[row['submission_id']].append(row)
    papers = []
    for row in release.snapshot['rows']:
        paper_id = row['submission_id']
        submission = db.get(Submission, paper_id)
        try:
            content = build_marked_pdf(submission, row, questions[paper_id],
                                       release_id=release.id, title=release.snapshot['title'],
                                       rubrics=rubrics, paper_only=paper_only)
        except (OSError, ValueError) as error:
            raise ValueError('Could not create a marked PDF from an original paper. Check the original '
                             'files before retrying, or create a CSV-only release.') from error
        # Small inserts also work when the server limits the size of each SQL packet.
        db.add_all(GradeReleasePdfChunk(exam_id=release.exam_id, release_id=release.id, paper_id=paper_id,
                                       position=position, content=content[offset:offset + PDF_CHUNK_BYTES])
                   for position, offset in enumerate(range(0, len(content), PDF_CHUNK_BYTES)))
        db.flush()
        papers.append({'paper_id': paper_id, 'student_name': row['student_name'],
                       'student_number': row['student_number'], 'sha256': sha256(content).hexdigest()})
    release.snapshot = {**release.snapshot, 'marked_papers': papers}

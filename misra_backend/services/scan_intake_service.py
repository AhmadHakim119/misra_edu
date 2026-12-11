"""Bind instructor-confirmed paper ranges to the exact previewed scan."""
from hashlib import file_digest, sha256
from pathlib import Path
import re

from fastapi import HTTPException
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from sqlalchemy import inspect, or_, select

from models import (Batch, CourseEnrollment, Exam, ExamTemplateVersion, ProcessingJob, ScanIntake,
                    Student, Submission, SubmissionTemplate)
from services import exam_template_service
from services.audit_service import record_audit_event
from services.batch_split_service import split_ranges, validate_ranges
from services.job_queue_service import new_processing_job
from services.upload_security_service import upload_limits


PAGE_ID = re.compile(
    r'^\s*(?:student\s+(?:id|number|no\.?)|الرقم الجامعي)\s*[:#：]\s*'
    r'(?=[A-Za-z0-9-]*\d)([A-Za-z0-9][A-Za-z0-9-]{1,38}[A-Za-z0-9])\s*$', re.I,
)
ARABIC_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
OWNERSHIP_REQUIRED = 'Verify page ownership before grading. Use readable student IDs or verify the raster paper against an independent roster copy in the scan preview.'


class ScanOwnershipRequired(ValueError):
    pass


def owner_fingerprint(number, scan_scope):
    normalized = number.strip().translate(ARABIC_DIGITS).casefold()
    return sha256(f'{scan_scope}:{normalized}'.encode()).hexdigest()


def page_student_ids(path, *, scan_scope=None):
    """Read labelled IDs near the top of the PDF text layer, with no provider call."""
    owners = {}
    try:
        with Path(path).open('rb') as source:
            result = []
            for page in PdfReader(source).pages:
                header = []
                top = float(page.cropbox.top)
                bottom = top - float(page.cropbox.height) * .35

                def collect_header(text, user_matrix, text_matrix, _font, _font_size):
                    y = text_matrix[4] * user_matrix[1] + text_matrix[5] * user_matrix[3] + user_matrix[5]
                    if bottom <= y <= top:
                        header.append(text)

                page.extract_text(visitor_text=collect_header)
                labels = {match[1].casefold() for line in ''.join(header).splitlines()
                          if (match := PAGE_ID.fullmatch(line.translate(ARABIC_DIGITS)))}
                result.append([owner_fingerprint(label, scan_scope) if scan_scope else owners.setdefault(label, len(owners))
                               for label in sorted(labels)])
            return result
    except (OSError, PdfReadError) as error:
        raise ValueError('The PDF could not be read to verify page ownership.') from error


def ownership_issues(ids_by_page, ranges):
    issues = []
    groups = {}
    for first, last in ranges:
        pages = ids_by_page[first-1:last]
        unresolved = [page for page, ids in enumerate(pages, first) if not ids]
        if unresolved:
            issues.append({'code': 'missing_page_owner', 'pages': unresolved})
        owners = {owner for ids in pages for owner in ids}
        if len(owners) > 1:
            issues.append({'code': 'conflicting_page_owners', 'pages': list(range(first, last + 1))})
        elif not unresolved and owners:
            groups.setdefault(next(iter(owners)), []).append(first)
    issues.extend({'code': 'duplicate_page_owner', 'pages': starts}
                  for starts in groups.values() if len(starts) > 1)
    return issues


def check_template_paper(path, page_count):
    if page_count < 2:
        return
    ids = page_student_ids(path)
    if len(ids) != page_count or ownership_issues(ids, [(1, page_count)]):
        raise ValueError(OWNERSHIP_REQUIRED)


def grading_ownership_blocker(db, submission):
    if not inspect(db.connection()).has_table('submission_templates'):
        return None
    binding = db.get(SubmissionTemplate, submission.id)
    if binding is None:
        return None
    if submission.batch_id and inspect(db.connection()).has_table('scan_intakes'):
        confirmations = db.scalars(confirmed_intake(submission, binding.template_id, ScanIntake.confirmation))
        for confirmation in confirmations:
            owners = (confirmation or {}).get('paper_owners', (confirmation or {}).get('raster_papers', {}))
            proof = owners.get(submission.id)
            if proof is None:
                continue
            try:
                if proof['student_id'] == submission.student_id and proof['paper_sha256'] == scan_digest(Path(submission.original_file_path)):
                    return None
            except OSError:
                pass
            return OWNERSHIP_REQUIRED
    try:
        check_template_paper(submission.original_file_path, submission.page_count)
    except ValueError:
        return OWNERSHIP_REQUIRED
    return None


def confirmed_intake(submission, template_id, column):
    return (select(column).outerjoin(ProcessingJob, ProcessingJob.id == ScanIntake.job_id).where(
        ScanIntake.template_id == template_id,
        or_(ScanIntake.batch_id == submission.batch_id,
            (ProcessingJob.batch_id == submission.batch_id) &
            (ProcessingJob.institution_id == submission.institution_id)),
    ))


def require_schema(db):
    inspector = inspect(db.connection())
    if not inspector.has_table(ScanIntake.__tablename__) or not any(
        column['name'] == 'batch_id' for column in inspector.get_columns(ScanIntake.__tablename__)
    ):
        raise HTTPException(503, 'Apply the exam template migration to save scan previews.')


def scan_digest(path):
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def get_preview(db, exam_id, preview_id, *, lock=False):
    query = (select(ScanIntake).join(ExamTemplateVersion).where(
        ScanIntake.id == preview_id, ExamTemplateVersion.exam_id == exam_id,
    ))
    intake = db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)
    if intake is None:
        raise HTTPException(404, 'Scan preview not found.')
    return intake


def describe_preview(intake):
    proposal = intake.proposal
    ranges = proposal['page_ranges']
    proofs = proposal.get('raster_proofs', {})
    missing = {p for issue in proposal.get('ownership_issues', []) if issue['code'] == 'missing_page_owner'
               for p in issue['pages']}
    can_review = bool(proposal.get('page_fingerprints')) and bool(missing)
    verified_pages = {page for start, proof in proofs.items() for page in range(int(start), proof['last'] + 1)}
    return {
        **{key: value for key, value in proposal.items()
           if key not in {'page_student_ids', 'page_fingerprints', 'raster_proofs'}},
        'raster_review': [
            {'page_range': [first, last], 'student_id': proofs.get(str(first), {}).get('student_id')}
            for first, last in ranges if can_review and any(page in missing for page in range(first, last + 1))
        ],
        'ownership_issues': [issue for issue in proposal.get('ownership_issues', [])
                             if issue['code'] != 'missing_page_owner' or not verified_pages.issuperset(issue['pages'])],
        'preview_id': intake.id,
        'confirmed_page_ranges': intake.confirmation['page_ranges'] if intake.confirmation else None,
    }


def roster_query(exam):
    return select(Student).join(CourseEnrollment).where(
        CourseEnrollment.course_id == exam.course_id, Student.institution_id == exam.institution_id,
        Student.student_number.is_not(None), Student.student_number != '',
    )


def verify_raster_paper(db, exam, user, preview_id, first, student_id, stored):
    from services.template_alignment_service import page_fingerprint, render_pages

    intake = get_preview(db, exam.id, preview_id)
    fingerprints = intake.proposal.get('page_fingerprints') or []
    last = next((end for start, end in intake.proposal['page_ranges'] if start == first), None)
    if last is None or not fingerprints or intake.confirmation is not None:
        raise HTTPException(409, 'This paper cannot be verified in this preview. Open a current scan preview.')
    native = intake.proposal['page_student_ids'][first-1:last]
    native_owners = {owner for labels in native for owner in labels}
    if all(native) or len(native_owners) > 1:
        raise HTTPException(422, 'Reference review can resolve unreadable IDs only. Correct conflicting IDs in the original scan.')
    if stored.page_count != last - first + 1 or stored.extension != '.pdf':
        raise HTTPException(422, 'Choose the verified PDF for this student with the same number of pages.')
    roster_student = db.scalar(roster_query(exam).where(Student.id == student_id))
    if roster_student is None:
        raise HTTPException(422, 'Choose an enrolled student from this course roster.')
    if native_owners and native_owners != {owner_fingerprint(roster_student.student_number, intake.scan_sha256)}:
        raise HTTPException(422, 'The selected roster number differs from the readable ID in the original scan.')

    expected = fingerprints[first-1:last]
    actual = [page_fingerprint(page) for page in render_pages(stored.path.read_bytes())]
    mismatches = [page for page, (left, right) in enumerate(zip(expected, actual), first) if left != right]
    if len(actual) != len(expected) or mismatches:
        detail = ', '.join(map(str, mismatches))
        raise HTTPException(422, f'The verified PDF differs from scan pages {detail}.' if detail
                            else 'The verified PDF has a different number of rendered pages.')

    intake = get_preview(db, exam.id, preview_id, lock=True)
    if intake.confirmation is not None:
        raise HTTPException(409, 'This scan was already confirmed.')
    proofs = dict(intake.proposal.get('raster_proofs', {}))
    reference_digest = scan_digest(stored.path)
    if saved := proofs.get(str(first)):
        if saved['student_id'] != student_id or saved['reference_sha256'] != reference_digest:
            raise HTTPException(409, 'This paper already has a verified reference. Create a new preview to change it.')
        db.commit()
        return describe_preview(intake)
    if any(start != str(first) and proof['student_id'] == student_id for start, proof in proofs.items()):
        raise HTTPException(422, 'This roster student already has a verified paper in the scan.')
    proofs[str(first)] = {'student_id': student_id, 'last': last, 'verified_by': user.id,
                          'reference_sha256': reference_digest}
    intake.proposal = {**intake.proposal, 'raster_proofs': proofs}
    record_audit_event(db, institution_id=exam.institution_id, actor_id=user.id,
                       action='scan_paper_ownership_verified', entity_type='scan_intake', entity_id=intake.id,
                       details={'page_range': [first, last], 'student_id': student_id})
    db.commit()
    return describe_preview(intake)


def confirm_preview(db, exam, user, preview_id, stored, ranges, *, manual_marking=False):
    # Template approval takes the same exam lock, so confirmation sees the current version.
    exam_lock = select(Exam.id).where(Exam.id == exam.id, Exam.institution_id == user.institution_id)
    if db.scalar(exam_lock.with_for_update()) is None:
        raise HTTPException(404, 'Exam not found.')
    intake = get_preview(db, exam.id, preview_id, lock=True)
    if stored.page_count != intake.proposal['page_count'] or scan_digest(stored.path) != intake.scan_sha256:
        raise HTTPException(409, 'This PDF differs from the reviewed scan. Preview it before confirming.')
    try:
        ranges = validate_ranges(ranges, stored.page_count)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error

    if intake.confirmation is not None:
        if ranges != intake.confirmation['page_ranges']:
            raise HTTPException(409, 'This scan preview was already confirmed with different page ranges.')
        if manual_marking != intake.confirmation.get('manual_marking', False):
            raise HTTPException(409, 'This scan preview was already confirmed with a different marking workflow.')
        job = db.get(ProcessingJob, intake.job_id) if intake.job_id else None
        batch = db.get(Batch, intake.batch_id if intake.batch_id else job.batch_id)
        db.commit()
        return batch, job, False

    template = exam_template_service.current_template(db, exam.id, lock=True)
    if template is None or template.id != intake.template_id:
        raise HTTPException(409, 'The exam template changed. Review the scan split against the current template.')

    from services.exam_setup_service import require_ready

    require_ready(db, exam.id)
    page_limit = upload_limits().max_pdf_pages
    if any(last - first + 1 > page_limit for first, last in ranges):
        raise HTTPException(413, f'Each student paper must contain at most {page_limit} pages.')
    expected = list(range(1, len(template.manifest['pages']) + 1))
    matches = intake.proposal.get('template_pages') or []
    if any(matches[first-1:last] != expected for first, last in ranges):
        raise HTTPException(422, 'Each paper must contain all template pages in order. Correct the scan and create a new preview.')
    ids = intake.proposal.get('page_student_ids')
    if ids is None or len(ids) != stored.page_count:
        raise HTTPException(409, 'This preview has no page ownership check. Create a new preview.')
    issues = ownership_issues(ids, ranges)
    if any(issue['code'] == 'conflicting_page_owners' for issue in issues):
        raise HTTPException(422, 'A proposed paper contains different student IDs. Correct the scan and create a new preview.')
    if any(issue['code'] == 'duplicate_page_owner' for issue in issues):
        raise HTTPException(422, 'Two proposed papers have the same student ID. Correct the scan and create a new preview.')
    proofs = {}
    reviewed_ids = list(ids)
    for first, last in ranges:
        if all(ids[first-1:last]):
            continue
        proof = intake.proposal.get('raster_proofs', {}).get(str(first))
        if not proof or proof['last'] != last:
            raise HTTPException(422, OWNERSHIP_REQUIRED)
        roster_student = db.scalar(roster_query(exam).where(Student.id == proof['student_id']))
        if roster_student is None:
            raise HTTPException(422, OWNERSHIP_REQUIRED)
        owner = owner_fingerprint(roster_student.student_number, intake.scan_sha256)
        reviewed_ids[first-1:last] = [labels or [owner] for labels in ids[first-1:last]]
        proofs[first] = proof
    if ownership_issues(reviewed_ids, ranges):
        raise HTTPException(422, 'Page ownership conflicts with the roster or a student has more than one proposed paper.')

    roster_owners = {}
    if manual_marking:
        for student in db.scalars(roster_query(exam)):
            owner = owner_fingerprint(student.student_number, intake.scan_sha256)
            roster_owners.setdefault(owner, []).append(student.id)
        if any(first not in proofs and len(roster_owners.get(reviewed_ids[first - 1][0], [])) != 1
               for first, _ in ranges):
            raise HTTPException(422, 'Every paper must match one enrolled student before manual marking.')

    paths = []
    try:
        paths = split_ranges(stored, ranges)
        batch = Batch(institution_id=exam.institution_id, exam_id=exam.id,
                      total_count=len(ranges), completed_count=len(ranges) if manual_marking else 0,
                      status='completed' if manual_marking else 'queued')
        db.add(batch)
        db.flush()
        papers = [Submission(institution_id=exam.institution_id, exam_id=exam.id, batch_id=batch.id,
                             original_file_path=path, page_count=last - first + 1, status='uploaded')
                  for path, (first, last) in zip(paths, ranges, strict=True)]
        db.add_all(papers)
        exam_template_service.bind_template(db, template, papers)
        raster_papers = {}
        paper_owners = {}
        for paper, (first, _) in zip(papers, ranges, strict=True):
            if proof := proofs.get(first):
                paper.student_id = proof['student_id']
                paper.identity_status = 'matched'
                raster_papers[paper.id] = {**proof, 'paper_sha256': scan_digest(Path(paper.original_file_path))}
            elif manual_marking:
                paper.student_id, = roster_owners[reviewed_ids[first - 1][0]]
                paper.identity_status = 'matched'
                paper_owners[paper.id] = {'student_id': paper.student_id,
                                         'paper_sha256': scan_digest(Path(paper.original_file_path))}
        job = None
        if not manual_marking:
            job = new_processing_job(
                institution_id=exam.institution_id, requested_by=user.id, job_type='ocr_batch',
                batch_id=batch.id, progress_total=len(papers), progress_message='Waiting for a worker',
                payload={'submission_ids': [paper.id for paper in papers]},
            )
            db.add(job)
            db.flush()
            intake.job_id = job.id
        intake.batch_id = batch.id
        intake.confirmation = {
            'confirmed_by': user.id,
            'original_pdf': stored.path.name,
            'page_ranges': ranges,
            'raster_papers': raster_papers,
            'manual_marking': manual_marking,
        }
        if manual_marking:
            intake.confirmation = {**intake.confirmation, 'paper_owners': {**paper_owners, **raster_papers}}
        record_audit_event(
            db, institution_id=exam.institution_id, actor_id=user.id, action='paper_batch_uploaded',
            entity_type='batch', entity_id=batch.id,
            details={'exam_id': exam.id, 'scan_preview_id': intake.id,
                     'submission_count': len(papers), 'job_id': job.id if job else None, 'job_created': job is not None},
        )
        db.commit()
    except Exception:
        db.rollback()
        for path in paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass
        raise
    return batch, job, True
